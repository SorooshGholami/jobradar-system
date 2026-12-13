"""Jobs are kept while open (3 days only from 2026-10-11 to 1.8.0); deleted roles must not come back as new."""

import json
from datetime import datetime, timedelta, timezone

from jobradar.db import connect, migrate
from jobradar.models import RawJob
from jobradar.sources.base import QueryOutcome

NOW = datetime(2026, 10, 11, 12, 0, tzinfo=timezone.utc)


def _insert(conn, job_id, source, source_id, key, first_seen, canonical=None, posted=None):
    conn.execute(
        "INSERT INTO jobs (id, source, source_id, url, title, company, posted_at, first_seen_at, last_seen_at, dedupe_key, canonical_id) "
        "VALUES (?, ?, ?, 'u', 'Admin', 'Acme', ?, ?, ?, ?, ?)",
        (job_id, source, source_id, posted, first_seen, first_seen, key, canonical),
    )
    conn.execute(
        "INSERT INTO analysis (job_id, rules_json, score, breakdown_json, status, analysed_at) VALUES (?, '{}', 50, '{}', 'skipped', 't')",
        (job_id,),
    )


def _ago(days=0, hours=0):
    return (NOW - timedelta(days=days, hours=hours)).isoformat(timespec="seconds")


def _listed(conn, run_id, started, source="hexjobs"):
    """A run in which the source listed offers: unseen time counts from the newest one."""
    conn.execute("INSERT INTO runs (run_id, started_at, finished_at, trigger, status) VALUES (?, ?, ?, 'scheduler', 'ok')", (run_id, started, started))
    conn.execute(
        "INSERT INTO source_runs (run_id, source, query, fetched, new, status, duration_ms) VALUES (?, ?, 'q', 10, 0, 'ok', 1)",
        (run_id, source),
    )


def _seen(conn, job_id, last_seen, expires=None):
    conn.execute("UPDATE jobs SET last_seen_at = ?, raw_json = ? WHERE id = ?", (last_seen, json.dumps({"expires_at": expires}), job_id))


def test_roles_are_kept_while_open_and_deleted_once_gone(tmp_path):
    """Until 1.8.0 a role was deleted 3 days after it was found: on 2026-10-12 that had deleted 73
    roles at >= 60 that were still listed and not expired."""
    from jobradar.retention import purge_old_jobs

    jobs_path, tracker_path = migrate(tmp_path)
    conn = connect(jobs_path, wal=True)
    tracker = connect(tracker_path)
    _listed(conn, "r1", _ago(hours=1))
    # Hexjobs lists every open offer again on each run: kept while listed, whatever its age.
    _insert(conn, "hx-listed", "hexjobs", "s1", "acme|admin", _ago(days=20))
    _seen(conn, "hx-listed", _ago(hours=1), expires=(NOW + timedelta(days=9)).isoformat())
    _insert(conn, "hx-gone", "hexjobs", "s2", "beta|admin", _ago(days=6))
    _seen(conn, "hx-gone", _ago(days=4))  # no run listed it for 4 days
    _insert(conn, "hx-expired", "hexjobs", "s3", "gamma|admin", _ago(days=6))
    _seen(conn, "hx-expired", _ago(hours=1), expires=(NOW - timedelta(days=1)).isoformat())
    # LinkedIn / Indeed cannot be re-checked (48 h look-back): kept 14 days from posted / found.
    _insert(conn, "li-young", "linkedin", "l1", "delta|admin", _ago(days=5))
    _insert(conn, "li-old", "linkedin", "l2", "epsilon|admin", _ago(days=15))
    _insert(conn, "li-posted-old", "indeed", "i1", "zeta|admin", _ago(days=1), posted=(NOW - timedelta(days=20)).date().isoformat())
    # One open copy keeps the whole role; an application keeps it too (hidden does not).
    _insert(conn, "mix-li", "linkedin", "l3", "eta|admin", _ago(days=20))
    _insert(conn, "mix-hx", "hexjobs", "s4", "eta|admin", _ago(days=20), canonical="mix-li")
    _seen(conn, "mix-hx", _ago(hours=1))
    _insert(conn, "applied", "linkedin", "a1", "theta|admin", _ago(days=30))
    _insert(conn, "hidden", "linkedin", "h1", "iota|admin", _ago(days=30))
    tracker.execute("INSERT INTO applications (job_id, status, updated_at) VALUES ('applied', 'applied', 't')")
    tracker.execute("INSERT INTO applications (job_id, status, updated_at) VALUES ('hidden', 'hidden', 't')")
    tracker.commit()
    conn.commit()

    result = purge_old_jobs(conn, tracker, keep_days=14, unseen_days=3, forget_days=30, now=NOW)
    conn.commit()
    assert {row["id"] for row in conn.execute("SELECT id FROM jobs")} == {"hx-listed", "li-young", "mix-li", "mix-hx", "applied"}
    assert (result["deleted_roles"], result["deleted_rows"]) == (5, 5)
    assert conn.execute("SELECT count(*) AS n FROM analysis WHERE job_id IN ('hx-gone', 'li-old', 'hidden')").fetchone()["n"] == 0
    forgotten = {row["source_id"] for row in conn.execute("SELECT source_id FROM forgotten")}
    assert forgotten == {"s2", "s3", "l2", "i1", "h1"}

    # Five days without a run (laptop off): unseen time counts from the newest listing, so the
    # listed offer stays.
    purge_old_jobs(conn, tracker, keep_days=14, unseen_days=3, forget_days=30, now=NOW + timedelta(days=5))
    assert "hx-listed" in {row["id"] for row in conn.execute("SELECT id FROM jobs")}
    # keep_days 0 keeps everything.
    assert purge_old_jobs(conn, tracker, keep_days=0, unseen_days=3, forget_days=30, now=NOW + timedelta(days=400))["deleted_rows"] == 0
    conn.close()
    tracker.close()


def test_forgotten_entries_are_dropped_after_forget_days(tmp_path):
    from jobradar.retention import purge_old_jobs

    jobs_path, tracker_path = migrate(tmp_path)
    conn = connect(jobs_path, wal=True)
    tracker = connect(tracker_path)
    _insert(conn, "li-old", "linkedin", "l2", "epsilon|admin", _ago(days=15))
    conn.commit()
    purge_old_jobs(conn, tracker, keep_days=14, unseen_days=3, forget_days=30, now=NOW)
    conn.commit()
    assert conn.execute("SELECT count(*) AS n FROM forgotten").fetchone()["n"] == 1
    result = purge_old_jobs(conn, tracker, keep_days=14, unseen_days=3, forget_days=30, now=NOW + timedelta(days=31))
    conn.commit()
    assert result["forgotten_dropped"] == 1
    assert conn.execute("SELECT count(*) AS n FROM forgotten").fetchone()["n"] == 0
    conn.close()
    tracker.close()


def _job(source="indeed", source_id="1"):
    return RawJob(
        source=source, source_id=source_id, url=f"https://example.test/{source}/{source_id}", title="Linux Administrator",
        company="Acme", city="Kraków", country="PL", description="Linux bash monitoring in Kraków for a hybrid team. We use python.",
    )


def test_a_deleted_role_does_not_come_back_as_new(loaded):
    from jobradar.pipeline.run import execute, skip_detail_ids

    config, profile = loaded
    offered = [_job()]

    def collect(queries, config, conn, stop_check):
        return [QueryOutcome(query=queries[0], jobs=list(offered))]

    assert execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": collect}) == 0
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    conn.execute("UPDATE jobs SET first_seen_at = '2026-01-01T00:00:00+00:00'")  # found long ago
    conn.commit()
    conn.close()
    # The next run deletes it before collecting, and the board still listing it does not re-add it,
    # not even from another board (same company and title).
    offered.append(_job("hexjobs", "slug-1"))
    assert execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": collect}) == 0
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    assert conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 0
    # The other board's copy is remembered too, with the role's time, so its detail page is not
    # fetched again on every run (it was until 1.6.2).
    forgotten = conn.execute("SELECT source, source_id, forgotten_at FROM forgotten ORDER BY source").fetchall()
    assert [(row["source"], row["source_id"]) for row in forgotten] == [("hexjobs", "slug-1"), ("indeed", "1")]
    assert forgotten[0]["forgotten_at"] == forgotten[1]["forgotten_at"]
    assert skip_detail_ids(conn, "hexjobs") == {"slug-1"}
    conn.close()


def test_forgotten_hexjobs_offers_skip_the_detail_fetch(tmp_path):
    from jobradar.pipeline.run import skip_detail_ids

    jobs_path, _tracker = migrate(tmp_path)
    conn = connect(jobs_path, wal=True)
    conn.execute("INSERT INTO forgotten (source, source_id, dedupe_key, forgotten_at) VALUES ('hexjobs', 'slug-9', 'k', 't')")
    assert skip_detail_ids(conn, "hexjobs") == {"slug-9"}
    conn.close()


def test_the_inbox_shows_open_roles_of_any_age_and_flags_the_new_ones():
    from jobradar_panel.store import PIPELINE, filter_jobs, is_new

    old = (NOW - timedelta(days=4)).isoformat()
    fresh = (NOW - timedelta(days=1)).isoformat()
    jobs = [
        {"id": "old", "status": "new", "score": 90, "role_since": old, "first_seen_at": fresh},
        {"id": "fresh", "status": "new", "score": 80, "role_since": fresh, "first_seen_at": fresh},
    ]
    assert [job["id"] for job in filter_jobs(jobs, now=NOW)] == ["old", "fresh"]
    assert [is_new(job, 3, now=NOW) for job in jobs] == [False, True]  # from the role's earliest copy
    assert is_new(jobs[1], 0, now=NOW) is False
    assert "saved" not in PIPELINE and PIPELINE[0] == "applied"


def test_an_applied_job_leaves_the_inbox_for_pipeline():
    """Asked for on 2026-10-12: after Mark applied the job is no longer listed in the Inbox."""
    from jobradar_panel.store import filter_jobs

    jobs = [
        {"id": "open", "status": "new", "score": 80, "first_seen_at": NOW.isoformat()},
        {"id": "applied", "status": "applied", "score": 90, "first_seen_at": NOW.isoformat()},
        {"id": "interview", "status": "interview", "score": 70, "first_seen_at": NOW.isoformat()},
    ]
    assert [job["id"] for job in filter_jobs(jobs, now=NOW, hide_tracked=True)] == ["open"]
    assert [job["id"] for job in filter_jobs(jobs, now=NOW, hide_tracked=True, status="applied")] == ["applied"]
    assert [job["id"] for job in filter_jobs(jobs, now=NOW, hide_tracked=True, status="new")] == ["open"]
    assert len(filter_jobs(jobs, now=NOW)) == 3  # without the flag nothing is hidden


def test_purge_dry_run_deletes_nothing(loaded, capsys):
    from jobradar.cli import main

    config, _profile = loaded
    jobs_path, _tracker = migrate(config.data_dir)
    conn = connect(jobs_path, wal=True)
    _insert(conn, "old1", "indeed", "o1", "acme|admin", "2026-01-01T00:00:00+00:00")
    conn.commit()
    conn.close()
    assert main(["purge", "--dry-run"]) == 0
    assert "1 role" in capsys.readouterr().out
    conn = connect(jobs_path, wal=True)
    assert conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 1
    conn.close()


def test_a_role_posted_before_the_window_is_dropped_before_the_llm(loaded):
    """Found for the first time today but posted on the board long ago: the card would show the old
    posting date, so it is deleted right after collecting, without an analysis."""
    from jobradar.pipeline.run import execute

    config, profile = loaded
    job = _job()
    job.posted_at = "2026-01-01"

    def collect(queries, config, conn, stop_check):
        return [QueryOutcome(query=queries[0], jobs=[job])]

    assert execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": collect}) == 0
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    assert conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 0
    assert conn.execute("SELECT count(*) AS n FROM analysis").fetchone()["n"] == 0
    assert conn.execute("SELECT count(*) AS n FROM forgotten").fetchone()["n"] == 1
    conn.close()


def test_compact_shrinks_the_file_in_wal_mode(tmp_path):
    """After the first real purge (2026-10-11) VACUUM left jobradar.db at 21 MB plus a 20 MB WAL:
    in WAL mode the file only shrinks after a checkpoint."""
    from jobradar.retention import compact

    jobs_path, _tracker = migrate(tmp_path)
    conn = connect(jobs_path, wal=True)
    for number in range(1500):
        _insert(conn, f"j{number}", "indeed", str(number), f"k{number}", "2026-10-01T00:00:00+00:00")
    conn.execute("UPDATE jobs SET description = ?", ("x" * 2000,))
    conn.commit()
    conn.execute("DELETE FROM analysis")
    conn.execute("DELETE FROM jobs")
    conn.commit()
    assert compact(conn)
    wal = jobs_path.with_name(jobs_path.name + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0
    assert jobs_path.stat().st_size < 300_000
    conn.close()


def test_dismissed_open_role_is_purged_and_forgotten_immediately(tmp_path):
    """A fresh open role marked 'hidden' (Dismiss in the panel) is deleted on the next purge with
    all its copies and added to forgotten so boards never bring it back or re-bill the LLM."""
    from jobradar.retention import purge_old_jobs

    jobs_path, tracker_path = migrate(tmp_path)
    conn = connect(jobs_path, wal=True)
    tracker = connect(tracker_path)
    _insert(conn, "keep-1", "indeed", "k1", "acme|linux", _ago(hours=2))
    _insert(conn, "bad-1", "indeed", "b1", "nope|devops", _ago(hours=1))
    _insert(conn, "bad-2", "hexjobs", "b2", "nope|devops", _ago(hours=1), canonical="bad-1")
    tracker.execute("INSERT INTO applications (job_id, status, updated_at) VALUES ('bad-1', 'hidden', 't')")
    tracker.commit()
    conn.commit()

    result = purge_old_jobs(conn, tracker, keep_days=14, unseen_days=3, forget_days=30, now=NOW)
    conn.commit()
    assert (result["deleted_roles"], result["deleted_rows"]) == (1, 2)
    assert [row["id"] for row in conn.execute("SELECT id FROM jobs")] == ["keep-1"]
    assert conn.execute("SELECT count(*) AS n FROM analysis WHERE job_id IN ('bad-1', 'bad-2')").fetchone()["n"] == 0
    forgotten = {(row["source"], row["source_id"]) for row in conn.execute("SELECT source, source_id FROM forgotten")}
    assert forgotten == {("indeed", "b1"), ("hexjobs", "b2")}

    # Even with keep_days=0 (age expiry off), newly dismissed roles are still purged.
    _insert(conn, "bad-3", "eures", "b3", "other|admin", _ago(hours=1))
    tracker.execute("INSERT INTO applications (job_id, status, updated_at) VALUES ('bad-3', 'hidden', 't')")
    tracker.commit()
    conn.commit()
    res0 = purge_old_jobs(conn, tracker, keep_days=0, unseen_days=3, forget_days=30, now=NOW)
    conn.commit()
    assert (res0["deleted_roles"], res0["deleted_rows"]) == (1, 1)
    assert [row["id"] for row in conn.execute("SELECT id FROM jobs")] == ["keep-1"]
    conn.close()
    tracker.close()


def test_zombie_catalog_posts_and_expired_sibling_copies_are_pruned(tmp_path):
    from jobradar.retention import purge_old_jobs, skip_forgotten

    jobs_path, tracker_path = migrate(tmp_path)
    conn = connect(jobs_path, wal=True)
    tracker = connect(tracker_path)
    # Ancient devitjobs listing still returned by the board: purged even though last_seen is today.
    _insert(conn, "dv-zombie", "devitjobs", "z1", "nl|old|admin", _ago(hours=1), posted="2025-03-17")
    # Open group with an expired older copy + a live newer copy: expired copy is pruned without
    # blocking future reposts of the same dedupe_key.
    _insert(conn, "hx-old", "hexjobs", "old-slug", "acme|platform", _ago(days=40))
    _seen(conn, "hx-old", _ago(days=30), expires=(NOW - timedelta(days=10)).isoformat())
    _insert(conn, "hx-live", "hexjobs", "live-slug", "acme|platform", _ago(days=2), canonical="hx-old")
    _seen(conn, "hx-live", _ago(hours=1), expires=(NOW + timedelta(days=10)).isoformat())
    conn.commit()

    result = purge_old_jobs(conn, tracker, keep_days=14, unseen_days=3, forget_days=30, now=NOW)
    conn.commit()
    assert result["deleted_roles"] == 1  # dv-zombie
    assert result["deleted_rows"] == 2   # dv-zombie + hx-old
    rows = [dict(r) for r in conn.execute("SELECT id, canonical_id FROM jobs")]
    assert rows == [{"id": "hx-live", "canonical_id": None}]
    # Dead slug is remembered, but a brand-new repost of acme|platform is NOT blocked.
    assert skip_forgotten(conn, "hexjobs", "old-slug", "acme|platform") is True
    assert skip_forgotten(conn, "hexjobs", "future-slug", "acme|platform") is False
    conn.close()
    tracker.close()
