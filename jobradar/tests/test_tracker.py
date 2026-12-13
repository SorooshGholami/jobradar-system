from jobradar.db import connect, migrate
from jobradar.models import RawJob
from jobradar.pipeline.run import execute
from jobradar.sources.base import QueryOutcome
from jobradar_panel.store import Store


def test_status_transitions_write_events(tmp_path):
    jobs, tracker = migrate(tmp_path)
    conn = connect(jobs, wal=True)
    conn.execute(
        """
        INSERT INTO jobs (
            id, source, source_id, url, title, company, city, dedupe_key, first_seen_at, last_seen_at
        ) VALUES ('job-1', 'indeed', '1', 'https://example.test', 'Linux Administrator', 'Acme', 'Kraków', 'k', 't', 't')
        """
    )
    conn.commit()
    conn.close()
    store = Store(jobs, tracker)
    store.set_status("job-1", "saved", note="keep")
    store.set_status("job-1", "applied", cv_version="CV-1", applied_at="2026-10-04", note="sent")
    events = store.tracker.execute("SELECT from_state, to_state, note FROM events ORDER BY id").fetchall()
    assert [(row["from_state"], row["to_state"]) for row in events] == [(None, "saved"), ("saved", "applied")]
    assert events[1]["note"] == "sent"
    application = store.tracker.execute("SELECT status, cv_version FROM applications").fetchone()
    assert application["status"] == "applied"
    assert application["cv_version"] == "CV-1"
    store.close()


def test_collector_run_does_not_modify_tracker(loaded):
    config, profile = loaded
    migrate(config.data_dir)
    store = Store(config.data_dir / "jobradar.db", config.data_dir / "tracker.db")
    store.set_status("not-a-job", "saved", notes="leave me")
    store.close()
    before = (config.data_dir / "tracker.db").read_bytes()

    def collect(queries, config, conn, stop_check):
        return [QueryOutcome(query="q", jobs=[RawJob(
            source="indeed", source_id="9", url="https://example.test/9",
            title="Linux Administrator", company="Acme", city="Kraków",
            description="Linux bash monitoring.",
        )])]

    code = execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": collect})
    assert code == 0
    after_store = Store(config.data_dir / "jobradar.db", config.data_dir / "tracker.db")
    row = after_store.tracker.execute("SELECT status, notes FROM applications WHERE job_id = 'not-a-job'").fetchone()
    events = after_store.tracker.execute("SELECT count(*) AS n FROM events").fetchone()["n"]
    after_store.close()
    assert row["status"] == "saved"
    assert row["notes"] == "leave me"
    assert events == 1
    _ = before


def test_canonical_jobs_are_cached_until_a_database_changes(tmp_path):
    jobs, tracker = migrate(tmp_path)

    def add_job(job_id: str, source_id: str) -> None:
        conn = connect(jobs, wal=True)
        conn.execute(
            """
            INSERT INTO jobs (
                id, source, source_id, url, title, company, city, dedupe_key, first_seen_at, last_seen_at
            ) VALUES (?, 'indeed', ?, 'https://example.test', 'Linux Administrator', ?, 'Kraków', ?, 't', 't')
            """,
            (job_id, source_id, f"Acme {job_id}", f"k-{job_id}"),
        )
        conn.commit()
        conn.close()

    add_job("job-1", "1")
    store = Store(jobs, tracker)
    first = store.canonical_jobs()
    again = store.canonical_jobs()
    assert again[0] is first[0]  # served from the cache, no rebuild

    store.set_status("job-1", "saved")  # the panel's own tracker write
    assert store.canonical_jobs()[0]["status"] == "saved"

    add_job("job-2", "2")  # a collection run commits from another connection
    assert len(store.canonical_jobs()) == 2
    store.close()


def test_an_application_follows_the_role_when_its_canonical_copy_changes(tmp_path):
    """Saved on LinkedIn; later the same role comes from Hexjobs (higher priority) and becomes the
    canonical copy. The application must stay visible and further moves must update it."""
    jobs, tracker = migrate(tmp_path)
    conn = connect(jobs, wal=True)
    insert = """
        INSERT INTO jobs (id, source, source_id, url, title, company, city, dedupe_key, canonical_id, first_seen_at, last_seen_at)
        VALUES (?, ?, ?, ?, 'Linux Administrator', 'Acme', 'Kraków', 'acme|linux administrator', ?, 't', 't')
    """
    conn.execute(insert, ("li-1", "linkedin", "1", "https://linkedin.test/1", None))
    conn.commit()
    store = Store(jobs, tracker)
    store.set_status("li-1", "saved", notes="call Anna")
    # The Hexjobs copy arrives and wins.
    conn.execute(insert, ("hx-1", "hexjobs", "1", "https://board.test/1", None))
    conn.execute("UPDATE jobs SET canonical_id = 'hx-1' WHERE id = 'li-1'")
    conn.commit()
    conn.close()
    shown = store.canonical_jobs()
    assert [job["id"] for job in shown] == ["hx-1"]
    assert shown[0]["status"] == "saved" and shown[0]["notes"] == "call Anna"
    store.set_status("hx-1", "applied", cv_version="CV-1")
    rows = store.tracker.execute("SELECT job_id, status FROM applications").fetchall()
    assert [(row["job_id"], row["status"]) for row in rows] == [("li-1", "applied")]  # one record, moved on
    events = store.tracker.execute("SELECT from_state, to_state FROM events ORDER BY id").fetchall()
    assert [(row["from_state"], row["to_state"]) for row in events] == [(None, "saved"), ("saved", "applied")]
    assert "Linux Administrator" in store.applications_csv()
    store.close()
