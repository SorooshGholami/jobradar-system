from jobradar.db import connect, job_id, migrate, upsert_job
from jobradar.models import RawJob
from jobradar.pipeline.dedupe import SOURCE_PRIORITY, assign_canonical
from jobradar.pipeline.normalize import dedupe_key


def test_three_sources_collapse_to_hexjobs(tmp_path):
    jobs_path, _tracker = migrate(tmp_path)
    conn = connect(jobs_path, wal=True)
    key = dedupe_key("Acme Sp. z o.o.", "Linux Administrator (k/m)", "Kraków")
    for source in ("indeed", "linkedin", "hexjobs"):
        raw = RawJob(
            source=source,
            source_id=f"{source}-1",
            url=f"https://example.test/{source}",
            title="Linux Administrator (k/m)",
            company="Acme Sp. z o.o.",
            city="Kraków",
            description="Linux bash monitoring",
        )
        upsert_job(conn, raw, city="Kraków", posting_lang="en", description_sha="abc", dedupe_key=key)
    assign_canonical(conn)
    conn.commit()
    rows = {row["source"]: row for row in conn.execute("SELECT * FROM jobs")}
    assert rows["hexjobs"]["canonical_id"] is None
    winner = rows["hexjobs"]["id"]
    assert winner == job_id("hexjobs", "hexjobs-1")
    assert rows["linkedin"]["canonical_id"] == winner
    assert rows["indeed"]["canonical_id"] == winner
    assert SOURCE_PRIORITY["hexjobs"] < SOURCE_PRIORITY["linkedin"] < SOURCE_PRIORITY["indeed"]
    conn.close()


def test_a_sighting_without_text_keeps_what_the_full_post_gave(tmp_path):
    """Since 1.7.0 the page of a known LinkedIn job is not opened again: its search card has no
    job type, salary or level, and used to overwrite the stored ones with nothing."""
    import json

    jobs_path, _tracker = migrate(tmp_path)
    conn = connect(jobs_path, wal=True)
    full = RawJob(
        source="linkedin", source_id="li-1", url="https://example.test/li-1", title="NOC Engineer", company="Acme",
        city="Kraków", description="Linux and monitoring.", contract_raw="fulltime", salary_min=9000, salary_max=12000,
        salary_currency="PLN", salary_period="month", tags=["Entry level"], raw={"job_function": "IT", "is_remote": False},
    )
    upsert_job(conn, full, city="Kraków", posting_lang="en", description_sha="abc", dedupe_key="acme|noc engineer")
    card = RawJob(
        source="linkedin", source_id="li-1", url="https://example.test/li-1", title="NOC Engineer", company="Acme",
        city="Kraków", tags=[], raw={"job_function": None, "is_remote": False},
    )
    assert upsert_job(conn, card, city="Kraków", posting_lang="en", description_sha="", dedupe_key="acme|noc engineer", seen_at="2026-10-13T06:00:00+00:00") is False
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert (row["contract_raw"], row["salary_min"], row["salary_max"], row["salary_period"]) == ("fulltime", 9000, 12000, "month")
    assert json.loads(row["tags_json"]) == ["Entry level"] and json.loads(row["raw_json"])["job_function"] == "IT"
    assert row["description"] == "Linux and monitoring." and row["last_seen_at"] == "2026-10-13T06:00:00+00:00"
    # A full sighting still replaces them.
    upsert_job(conn, RawJob(**{**full.__dict__, "contract_raw": "contract", "salary_min": None, "salary_max": None}),
               city="Kraków", posting_lang="en", description_sha="abc", dedupe_key="acme|noc engineer")
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert (row["contract_raw"], row["salary_min"]) == ("contract", None)
    conn.close()


def test_assign_canonical_prefers_active_repost_over_expired_older_copy(tmp_path):
    jobs_path, _tracker = migrate(tmp_path)
    conn = connect(jobs_path, wal=True)
    key = dedupe_key("Acme", "Platform Engineer", "Poznań")
    old = RawJob(
        source="hexjobs", source_id="old-1", url="https://theprotocol.it/old", title="Platform Engineer",
        company="Acme", city="Poznań", description="Linux ops", raw={"expires_at": "2026-10-17"},
    )
    fresh = RawJob(
        source="hexjobs", source_id="new-1", url="https://theprotocol.it/new", title="Platform Engineer",
        company="Acme", city="Poznań", description="Linux ops", raw={"expires_at": "2026-12-30"},
    )
    upsert_job(conn, old, city="Poznań", posting_lang="en", description_sha="a", dedupe_key=key, seen_at="2026-10-05T08:00:00+00:00")
    upsert_job(conn, fresh, city="Poznań", posting_lang="en", description_sha="a", dedupe_key=key, seen_at="2026-12-10T08:00:00+00:00")
    assign_canonical(conn, today="2026-12-10")
    rows = {row["source_id"]: row["canonical_id"] for row in conn.execute("SELECT source_id, canonical_id FROM jobs")}
    assert rows["new-1"] is None
    assert rows["old-1"] == job_id("hexjobs", "new-1")
    conn.close()
