import threading
import time
from datetime import datetime, timedelta, timezone

from jobradar.db import add_source_run, connect, finish_run, migrate, start_run
from jobradar.lock import RunLock
from jobradar.models import RawJob
from jobradar.pipeline.run import catch_up_due, daily_due, execute, request_stop, rescore_all
from jobradar.sources.base import QueryOutcome


def _job(source="indeed"):
    return RawJob(
        source=source,
        source_id="1",
        url=f"https://example.test/{source}/1",
        title="Linux Administrator",
        company="Acme",
        city="Kraków",
        country="PL",
        description="Linux bash monitoring in Kraków for a hybrid team. We use python.",
    )


def _ok_collector(source):
    def collect(queries, config, conn, stop_check):
        return [QueryOutcome(query=queries[0], jobs=[_job(source)])]

    return collect


def test_second_run_exits_4_and_duplicates_are_not_stored(loaded):
    config, profile = loaded
    code = execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": _ok_collector("indeed")})
    assert code == 0
    again = execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": _ok_collector("indeed")})
    assert again == 0
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    assert conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 1
    conn.close()
    lock = RunLock(config.lock_path)
    assert lock.acquire()
    held = execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": _ok_collector("indeed")})
    assert held == 4
    lock.release()


def _local(day, hour, minute=0):
    return datetime(2026, 10, day, hour, minute).astimezone()  # 2026-10-15 Thu, 16 Fri, 17 Sat


def test_the_daily_run_comes_once_a_day_when_the_computer_is_up(loaded):
    """1.16.0 (2026-10-19): the computer is off or asleep from 21:00 to 09:00, so the daily run
    starts 15 minutes after it starts or wakes, from 09:00, never from 19:00, once a day, never on
    a Friday. Counted from starts: on 2026-10-17 a catch-up frozen by sleep finished 38 h late."""
    config, _profile = loaded
    jobs, _tracker = migrate(config.data_dir)
    conn = connect(jobs, wal=True)
    woke = _local(17, 9, 40)
    assert daily_due(conn, config, _local(17, 9, 50), came_up=woke) is False  # 15 minutes after waking
    assert daily_due(conn, config, _local(17, 9, 55), came_up=woke) is True
    assert daily_due(conn, config, _local(17, 8, 30)) is False  # before 09:00
    assert daily_due(conn, config, _local(17, 19)) is False  # it would still run at 21:00
    assert daily_due(conn, config, _local(16, 12)) is False  # Friday is off
    start_run(conn, "thursday", "scheduler", _local(15, 9, 30).isoformat())
    finish_run(conn, "thursday", "ok", _local(17, 8, 49).isoformat())  # finished very late
    conn.commit()
    assert daily_due(conn, config, _local(17, 12)) is True  # Thursday's run is not Saturday's
    start_run(conn, "saturday", "scheduler", _local(17, 9, 55).isoformat())
    conn.commit()
    assert daily_due(conn, config, _local(17, 12)) is False  # once a day
    assert daily_due(conn, config, _local(18, 9, 20), came_up=_local(18, 9, 5)) is True  # Sunday
    assert catch_up_due(conn, config, _local(17, 12)) is False  # a missed day needs no catch-up any more
    conn.close()


def _linkedin_run(conn, run_id, finished, statuses, trigger="scheduler"):
    """A finished run whose LinkedIn queries ended with the given statuses ({query: status})."""
    start_run(conn, run_id, trigger, finished.isoformat())
    for query, status in statuses.items():
        add_source_run(conn, run_id=run_id, source="linkedin", query=query, fetched=0, new=0, status=status, duration_ms=0, error=None)
    finish_run(conn, run_id, "ok" if set(statuses.values()) == {"ok"} else "partial", finished.isoformat())
    conn.commit()


def test_linkedin_retries_and_ticks_do_not_count_as_the_daily_run(loaded):
    config, _profile = loaded
    jobs, _tracker = migrate(config.data_dir)
    conn = connect(jobs, wal=True)
    _linkedin_run(conn, "daily", _local(15, 9, 30), {"a": "blocked"})
    _linkedin_run(conn, "retry", _local(17, 10), {"a": "ok"}, trigger="retry")
    _linkedin_run(conn, "tick", _local(17, 11), {"a": "ok"}, trigger="trickle")
    assert daily_due(conn, config, _local(17, 12)) is True
    conn.close()


def test_a_daily_run_that_failed_is_not_started_again_that_day(loaded):
    """The panel checks every minute: a daily run that fails is not started again that day."""
    config, _profile = loaded
    jobs, _tracker = migrate(config.data_dir)
    conn = connect(jobs, wal=True)
    start_run(conn, "good", "scheduler", _local(15, 9, 30).isoformat())
    finish_run(conn, "good", "ok", _local(15, 10, 40).isoformat())
    start_run(conn, "failed", "scheduler", _local(17, 11).isoformat())
    finish_run(conn, "failed", "failed", _local(17, 11, 5).isoformat())
    conn.commit()
    assert daily_due(conn, config, _local(17, 12)) is False and catch_up_due(conn, config, _local(17, 12)) is False
    assert daily_due(conn, config, _local(18, 10, 30)) is True  # Sunday
    conn.close()


def test_a_linkedin_retry_that_died_early_still_counts(loaded):
    from jobradar.pipeline.run import linkedin_retry_due

    config, _profile = loaded
    # Retry mode: LinkedIn with the daily run, not in ticks (the example config ticks since 1.13.0).
    linkedin = config.sources.linkedin.model_copy(update={"retry_after_hours": 3, "max_retries": 2, "trickle_every_minutes": 0})
    jobs, _tracker = migrate(config.data_dir)
    conn = connect(jobs, wal=True)
    now = datetime.now(timezone.utc)
    _linkedin_run(conn, "blocked", now - timedelta(hours=4), {"a": "blocked"})
    start_run(conn, "dead", "retry", (now - timedelta(minutes=30)).isoformat())  # failed before LinkedIn
    finish_run(conn, "dead", "failed", (now - timedelta(minutes=30)).isoformat())
    conn.commit()
    assert linkedin_retry_due(conn, linkedin, now) is False
    assert linkedin_retry_due(conn, linkedin, now + timedelta(hours=2, minutes=31)) is True
    start_run(conn, "dead2", "retry", (now + timedelta(hours=3)).isoformat())
    finish_run(conn, "dead2", "failed", (now + timedelta(hours=3)).isoformat())
    conn.commit()
    assert linkedin_retry_due(conn, linkedin, now + timedelta(hours=6, minutes=1)) is False
    conn.close()


def test_linkedin_queries_skipped_by_a_block_keep_their_turn(loaded):
    from jobradar.config import enabled_queries
    from jobradar.pipeline.run import _queries_for

    config, _profile = loaded
    config.sources.linkedin.max_queries_per_run = 3
    texts = [query for _stage, _lang, query in enabled_queries(config)]
    jobs, _tracker = migrate(config.data_dir)
    conn = connect(jobs, wal=True)
    now = datetime.now(timezone.utc)
    assert _queries_for("linkedin", config, conn) == texts[:3]  # never searched: config order
    _linkedin_run(conn, "day1", now - timedelta(days=1), dict.fromkeys(texts[:3], "ok"))
    assert _queries_for("linkedin", config, conn) == texts[3:6]
    _linkedin_run(conn, "day2", now - timedelta(hours=5), {texts[3]: "blocked", texts[4]: "skipped", texts[5]: "skipped"})
    assert _queries_for("linkedin", config, conn) == texts[3:6]  # blocked / skipped ones go again
    _linkedin_run(conn, "retry", now - timedelta(hours=1), dict.fromkeys(texts[3:6], "ok"), trigger="retry")
    assert _queries_for("linkedin", config, conn) == texts[6:9]
    # A query that already fetched results before hitting 429 on detail pages advances its turn.
    start_run(conn, "tick-fetched", "trickle", (now - timedelta(minutes=30)).isoformat())
    add_source_run(conn, run_id="tick-fetched", source="linkedin", query=texts[6], fetched=10, new=4, status="blocked", duration_ms=0, error="429")
    finish_run(conn, "tick-fetched", "partial", (now - timedelta(minutes=29)).isoformat())
    # A query blocked twice in a row with 0 fetched also rotates past instead of stalling all countries.
    _linkedin_run(conn, "blk1", now - timedelta(minutes=20), {texts[7]: "blocked"}, trigger="trickle")
    _linkedin_run(conn, "blk2", now - timedelta(minutes=10), {texts[7]: "blocked"}, trigger="trickle")
    next_qs = _queries_for("linkedin", config, conn)
    assert texts[6] not in next_qs and texts[7] not in next_qs and texts[8] in next_qs
    conn.close()


def test_linkedin_retry_waits_after_a_block_and_has_a_limit(loaded):
    from jobradar.pipeline.run import linkedin_retry_due

    config, _profile = loaded
    # Retry mode: LinkedIn with the daily run, not in ticks (the example config ticks since 1.13.0).
    linkedin = config.sources.linkedin.model_copy(update={"retry_after_hours": 3, "max_retries": 2, "trickle_every_minutes": 0})
    jobs, _tracker = migrate(config.data_dir)
    conn = connect(jobs, wal=True)
    now = datetime.now(timezone.utc)
    assert linkedin_retry_due(conn, linkedin, now) is False  # no runs yet
    _linkedin_run(conn, "fine", now - timedelta(hours=8), {"a": "ok"})
    assert linkedin_retry_due(conn, linkedin, now) is False  # last attempt was not blocked
    _linkedin_run(conn, "blocked", now - timedelta(hours=2), {"a": "blocked", "b": "skipped"})
    assert linkedin_retry_due(conn, linkedin, now) is False  # too soon
    assert linkedin_retry_due(conn, linkedin, now + timedelta(hours=1, minutes=1)) is True
    assert linkedin_retry_due(conn, linkedin, now + timedelta(hours=11)) is False  # too old: the daily run takes over
    assert linkedin_retry_due(conn, linkedin.model_copy(update={"retry_after_hours": 0}), now + timedelta(hours=2)) is False
    assert linkedin_retry_due(conn, linkedin.model_copy(update={"enabled": False}), now + timedelta(hours=2)) is False
    _linkedin_run(conn, "retry1", now + timedelta(hours=1), {"a": "blocked"}, trigger="retry")
    assert linkedin_retry_due(conn, linkedin, now + timedelta(hours=3)) is False  # waits again after each try
    assert linkedin_retry_due(conn, linkedin, now + timedelta(hours=4, minutes=1)) is True
    _linkedin_run(conn, "retry2", now + timedelta(hours=4), {"a": "blocked"}, trigger="retry")
    assert linkedin_retry_due(conn, linkedin, now + timedelta(hours=7, minutes=1)) is False  # both retries used
    conn.close()


def test_panel_retries_linkedin_alone_after_a_block(loaded):
    from jobradar.cli import build_parser
    from jobradar_panel.runner import PanelRunner

    config, _profile = loaded
    config.sources.linkedin.trickle_every_minutes = 0  # retry mode, as before the ticks
    config.sources.linkedin.retry_after_hours = 1
    # The daily slot 5 h back, so the run 4 h ago came after it at any time of day (with 09:30 a
    # catch-up was due between 09:30 and 13:30, and the test failed then).
    config.schedule.daily_at = (datetime.now() - timedelta(hours=5)).strftime("%H:%M")
    jobs, _tracker = migrate(config.data_dir)
    conn = connect(jobs, wal=True)
    _linkedin_run(conn, "daily", datetime.now(timezone.utc) - timedelta(hours=4), {"a": "blocked"})
    conn.close()
    started = []

    class FakeProc:
        pid = 1
        stderr = []

        def poll(self):
            return 0

        def wait(self):
            return 0

    runner = PanelRunner(config, starter=lambda command: started.append(command) or FakeProc())
    runner.came_up -= timedelta(hours=1)  # up for an hour: past the wait after start-up
    assert runner.auto_start() == "retry"  # the daily run is recent, so no new one
    runner._thread.join(5)
    command = started[-1]
    args = build_parser().parse_args(command[command.index("run"):])
    assert (args.trigger, args.sources) == ("retry", "linkedin")


def test_stop_leaves_partial_and_releases_the_lock(loaded):
    config, profile = loaded
    started = threading.Event()

    def collect(queries, config, conn, stop_check):
        started.set()
        deadline = time.monotonic() + 5
        while not stop_check() and time.monotonic() < deadline:
            time.sleep(0.02)
        return [QueryOutcome(query=queries[0], jobs=[_job("indeed")], status="ok")]

    result = {}

    def run():
        result["code"] = execute(
            config,
            profile,
            no_llm=True,
            sources=["indeed"],
            collectors={"indeed": collect},
        )

    thread = threading.Thread(target=run)
    thread.start()
    assert started.wait(3)
    request_stop(config.data_dir)
    thread.join(5)
    assert result["code"] == 2
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    status = conn.execute("SELECT status FROM runs").fetchone()["status"]
    conn.close()
    assert status == "partial"
    lock = RunLock(config.lock_path)
    assert lock.acquire()
    lock.release()


def test_disabled_source_does_not_make_the_run_partial(loaded):
    config, profile = loaded
    config.sources.relocateme.enabled = False
    code = execute(config, profile, no_llm=True, sources=["relocateme", "indeed"], collectors={"indeed": _ok_collector("indeed")})
    assert code == 0
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    assert conn.execute("SELECT status FROM runs").fetchone()["status"] == "ok"
    reloc = conn.execute("SELECT status, error FROM source_runs WHERE source = 'relocateme'").fetchone()
    conn.close()
    assert (reloc["status"], reloc["error"]) == ("skipped", "disabled")


def test_rescore_refreshes_dedupe_keys_and_rules(loaded):
    config, profile = loaded

    def two_companies(queries, config, conn, stop_check):
        first = _job("indeed")
        first.company = "Amazon.com"
        second = _job("indeed")
        second.source_id = "2"
        second.url = "https://example.test/indeed/2"
        second.company = "Amazon"
        return [QueryOutcome(query=queries[0], jobs=[first, second])]

    assert execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": two_companies}) == 0
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    # Simulate rows written by an older version: a stale dedupe key and a stale score.
    conn.execute("UPDATE jobs SET canonical_id = NULL")
    conn.execute("UPDATE jobs SET dedupe_key = 'amazon com|linux administrator|krakow' WHERE company = 'Amazon.com'")
    conn.execute("UPDATE analysis SET score = 99, rules_json = '{}'")
    conn.commit()
    assert conn.execute("SELECT count(*) AS n FROM jobs WHERE canonical_id IS NULL").fetchone()["n"] == 2

    count = rescore_all(conn, config, profile)
    conn.commit()
    assert count == 1
    assert conn.execute("SELECT count(*) AS n FROM jobs WHERE canonical_id IS NULL").fetchone()["n"] == 1
    canonical = conn.execute("SELECT id FROM jobs WHERE canonical_id IS NULL").fetchone()["id"]
    row = conn.execute("SELECT score, rules_json FROM analysis WHERE job_id = ?", (canonical,)).fetchone()
    conn.close()
    assert row["score"] != 99
    assert '"skill_match_rules"' in row["rules_json"]


def test_a_sighting_without_description_keeps_the_stored_text(loaded):
    from jobradar.pipeline.run import known_source_ids

    config, profile = loaded

    def with_text(queries, config, conn, stop_check):
        return [QueryOutcome(query=queries[0], jobs=[_job("hexjobs")])]

    def summary_only(queries, config, conn, stop_check):
        job = _job("hexjobs")
        job.description = None
        return [QueryOutcome(query=queries[0], jobs=[job])]

    assert execute(config, profile, no_llm=True, sources=["hexjobs"], collectors={"hexjobs": with_text}) == 0
    assert execute(config, profile, no_llm=True, sources=["hexjobs"], collectors={"hexjobs": summary_only}) == 0
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    row = conn.execute("SELECT description, posting_lang FROM jobs WHERE source = 'hexjobs'").fetchone()
    assert row["description"] == _job().description
    assert row["posting_lang"] == "en"
    # Only rows that already hold a description count as known (their detail is not fetched again).
    assert known_source_ids(conn, "hexjobs") == {"1"}
    conn.execute("UPDATE jobs SET description = NULL WHERE source = 'hexjobs'")
    assert known_source_ids(conn, "hexjobs") == set()
    conn.close()



def test_llm_results_and_usage_survive_a_run_that_is_cut_off(loaded, monkeypatch):
    """A run killed mid-analysis (task time limit, laptop shut) must keep the LLM calls it paid for."""
    import pytest

    import jobradar.pipeline.run as run_module

    config, profile = loaded
    config.llm = config.llm.model_copy(update={"enabled": True})

    class CutOffAnalyser:
        def __init__(self, *args, **kwargs):
            self.calls = 0
            self.stopped = False

        def take_usage(self):
            return []

        def analyse(self, prompt):
            if self.calls >= 1:
                raise KeyboardInterrupt  # not an Exception: skips execute()'s final commit, like a kill
            self.calls += 1
            return {"skill_match_pct": 60, "stage": "A"}, "fake", "fake-model", "llm"

    monkeypatch.setattr(run_module, "providers_from_config", lambda llm_config: ["fake"])
    monkeypatch.setattr(run_module, "LLMAnalyser", CutOffAnalyser)

    def collect(queries, config, conn, stop_check):
        other = RawJob(
            source="indeed",
            source_id="2",
            url="https://example.test/indeed/2",
            title="Linux Administrator",
            company="Other Co",
            city="Kraków",
            country="PL",
            description="Linux bash monitoring in Kraków for a hybrid team. We use python.",
        )
        jobs = [_job("indeed"), other]
        return [QueryOutcome(query=queries[0], jobs=jobs)]

    with pytest.raises(KeyboardInterrupt):
        execute(config, profile, no_llm=False, sources=["indeed"], collectors={"indeed": collect})

    conn = connect(config.data_dir / "jobradar.db", wal=True)
    assert conn.execute("SELECT coalesce(sum(calls), 0) AS n FROM llm_usage").fetchone()["n"] == 1
    assert conn.execute("SELECT count(*) AS n FROM analysis WHERE status = 'llm'").fetchone()["n"] == 1
    conn.close()


def test_a_stored_llm_result_is_kept_when_no_fresh_one_comes(loaded, monkeypatch):
    """A stale result (old prompt_version) stays until a fresh call succeeds: budget spent,
    call failed or LLM off must not drop a paid analysis."""
    import json

    import jobradar.pipeline.run as run_module

    config, profile = loaded
    config.llm = config.llm.model_copy(update={"enabled": True})
    seen = []

    class FakeAnalyser:
        result = ({"skill_match_pct": 60, "stage": "A", "summary": "first"}, "fake", "fake-model", "llm")

        def __init__(self, *args, **kwargs):
            self.calls = 0
            self.stopped = False

        def take_usage(self):
            return []

        def analyse(self, prompt):
            self.calls += 1
            seen.append(prompt)
            return FakeAnalyser.result

    monkeypatch.setattr(run_module, "providers_from_config", lambda llm_config: ["fake"])
    monkeypatch.setattr(run_module, "LLMAnalyser", FakeAnalyser)
    execute(config, profile, no_llm=False, sources=["indeed"], collectors={"indeed": _ok_collector("indeed")})

    conn = connect(config.data_dir / "jobradar.db", wal=True)
    conn.execute("UPDATE analysis SET prompt_version = 'old'")
    conn.commit()
    conn.close()

    def stored():
        conn = connect(config.data_dir / "jobradar.db", wal=True)
        row = conn.execute("SELECT status, llm_json, prompt_version FROM analysis").fetchone()
        conn.close()
        return row["status"], json.loads(row["llm_json"] or "null"), row["prompt_version"]

    # The call fails: the old result stays and is still marked stale.
    FakeAnalyser.result = (None, None, None, "llm_failed")
    execute(config, profile, no_llm=False, sources=["indeed"], collectors={"indeed": _ok_collector("indeed")})
    status, llm, version = stored()
    assert (status, llm["summary"], version) == ("llm", "first", "old")
    # LLM off: same.
    execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": _ok_collector("indeed")})
    assert stored()[:1] == ("llm",) and stored()[1]["summary"] == "first"
    # A fresh result replaces it and clears the stale mark.
    FakeAnalyser.result = ({"skill_match_pct": 60, "stage": "A", "summary": "fresh"}, "fake", "fake-model", "llm")
    execute(config, profile, no_llm=False, sources=["indeed"], collectors={"indeed": _ok_collector("indeed")})
    status, llm, version = stored()
    assert (status, llm["summary"], version) == ("llm", "fresh", config.llm.prompt_version)


def test_foreigner_companies_skip_agencies_and_add_the_manual_list(loaded):
    from jobradar.pipeline.run import foreigner_companies

    config, profile = loaded
    config.scoring = config.scoring.model_copy(update={"sponsor_companies": ["Listed Sp. z o.o."]})
    jobs_path, _tracker = migrate(config.data_dir)
    conn = connect(jobs_path, wal=True)
    for job_id, company, signal in (("1", "Sky Corp", True), ("2", "Talent Recruitment", True), ("3", "Quiet Co", False)):
        conn.execute(
            "INSERT INTO jobs (id, source, source_id, url, title, company, first_seen_at, last_seen_at, dedupe_key) "
            "VALUES (?, 'indeed', ?, 'u', 'Admin', ?, 't', 't', ?)",
            (job_id, job_id, company, job_id),
        )
        rules_json = '{"foreigners_signal": true}' if signal else '{"foreigners_signal": false}'
        conn.execute(
            "INSERT INTO analysis (job_id, rules_json, score, breakdown_json, status, analysed_at) VALUES (?, ?, 50, '{}', 'skipped', 't')",
            (job_id, rules_json),
        )
    conn.commit()
    assert foreigner_companies(conn, config) == {"sky corp", "listed"}
    conn.close()


def test_scheduler_run_sends_a_toast_and_a_cli_run_does_not(loaded, monkeypatch):
    import jobradar.pipeline.run as run_module

    config, profile = loaded
    config.notify = config.notify.model_copy(update={"min_score": 0})
    config.schedule.days_off = []  # any day of the week
    sent = []
    monkeypatch.setattr(run_module, "notify_new_jobs", lambda conn, since, **kwargs: sent.append((since, kwargs)) or 1)
    # The daily run first: a Run now earlier the same day would stand in for it (1.16.0).
    assert execute(config, profile, trigger="scheduler", no_llm=True, sources=["indeed"], collectors={"indeed": _ok_collector("indeed")}) == 0
    assert len(sent) == 1 and sent[0][1]["url"] == "http://127.0.0.1:8765/"
    assert execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": _ok_collector("indeed")}) == 0
    assert len(sent) == 1  # a run from the command line sends none
    assert execute(config, profile, trigger="retry", no_llm=True, sources=["indeed"], collectors={"indeed": _ok_collector("indeed")}) == 0
    assert len(sent) == 2


def test_html_entities_in_names_are_decoded(loaded):
    config, profile = loaded

    def collect(queries, config, conn, stop_check):
        job = _job("indeed")
        job.company = "Procter &amp; Gamble"
        job.title = "Site Reliability Engineer &#8211; Kraków"
        return [QueryOutcome(query=queries[0], jobs=[job])]

    assert execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": collect}) == 0
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    row = conn.execute("SELECT title, company FROM jobs").fetchone()
    assert (row["title"], row["company"]) == ("Site Reliability Engineer \u2013 Kraków", "Procter & Gamble")
    # rescore decodes rows stored before the fix
    conn.execute("UPDATE jobs SET company = 'P&amp;P Solutions'")
    rescore_all(conn, config, profile)
    assert conn.execute("SELECT company FROM jobs").fetchone()["company"] == "P&P Solutions"
    conn.close()


def test_a_paid_llm_result_is_kept_when_the_rules_now_skip_the_job(loaded, monkeypatch):
    """rescore keeps it; the daily run dropped it (NASK SOC Analyst, 2026-10-07)."""
    import jobradar.pipeline.run as run_module

    config, profile = loaded
    config.llm = config.llm.model_copy(update={"enabled": True})

    class FakeAnalyser:
        def __init__(self, *args, **kwargs):
            self.calls = 0
            self.stopped = False

        def take_usage(self):
            return []

        def analyse(self, prompt):
            self.calls += 1
            return {"skill_match_pct": 70, "stage": "A", "summary": "paid"}, "fake", "fake-model", "llm"

    monkeypatch.setattr(run_module, "providers_from_config", lambda llm_config: ["fake"])
    monkeypatch.setattr(run_module, "LLMAnalyser", FakeAnalyser)
    execute(config, profile, no_llm=False, sources=["indeed"], collectors={"indeed": _ok_collector("indeed")})
    # The rules now skip it (threshold above any rules score).
    config.scoring = config.scoring.model_copy(update={"llm_skip_below_rules_score": 101})
    execute(config, profile, no_llm=False, sources=["indeed"], collectors={"indeed": _ok_collector("indeed")})
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    row = conn.execute("SELECT status, llm_json FROM analysis").fetchone()
    conn.close()
    assert row["status"] == "llm" and "paid" in row["llm_json"]


def test_no_llm_call_starts_after_the_run_time_limit(loaded, monkeypatch):
    """The daily task stops a run after 2 hours, before its backup: past
    run.llm_stop_after_minutes the jobs left wait for the next run."""
    import jobradar.pipeline.run as run_module

    config, profile = loaded
    config.llm = config.llm.model_copy(update={"enabled": True})
    calls = []

    class FakeAnalyser:
        def __init__(self, *args, **kwargs):
            self.calls = 0
            self.stopped = False

        def take_usage(self):
            return []

        def analyse(self, prompt):
            calls.append(prompt)
            self.calls += 1
            return {"skill_match_pct": 70, "stage": "A", "summary": "paid"}, "fake", "fake-model", "llm"

    monkeypatch.setattr(run_module, "providers_from_config", lambda llm_config: ["fake"])
    monkeypatch.setattr(run_module, "LLMAnalyser", FakeAnalyser)
    config.run.llm_stop_after_minutes = 1
    looks = []

    def clock():  # the run starts at 0; every later look is past 60 s
        looks.append(1)
        return 0.0 if len(looks) == 1 else 1000.0

    monkeypatch.setattr(run_module, "_wall", clock)
    assert execute(config, profile, no_llm=False, sources=["indeed"], collectors={"indeed": _ok_collector("indeed")}) == 0
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    assert conn.execute("SELECT status FROM analysis").fetchone()["status"] == "rules_only"
    conn.close()
    assert calls == []


def test_a_job_that_changes_group_leaves_a_canonical_row_behind(loaded):
    config, profile = loaded

    def first(queries, config, conn, stop_check):
        a = _job("indeed")
        b = _job("indeed")
        b.source_id, b.url = "2", "https://example.test/indeed/2"
        return [QueryOutcome(query=queries[0], jobs=[a, b])]

    def renamed(queries, config, conn, stop_check):
        a = _job("indeed")
        a.title = "Linux Administrator II"  # the canonical copy moves to another dedupe key
        return [QueryOutcome(query=queries[0], jobs=[a])]

    execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": first})
    execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": renamed})
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    groups = conn.execute(
        "SELECT dedupe_key, sum(canonical_id IS NULL) AS canon FROM jobs GROUP BY dedupe_key"
    ).fetchall()
    conn.close()
    assert len(groups) == 2 and all(row["canon"] == 1 for row in groups)


def test_a_run_stores_each_llm_request_with_its_tokens(loaded, monkeypatch):
    import json

    import jobradar.pipeline.run as run_module

    config, profile = loaded
    config.llm = config.llm.model_copy(update={"enabled": True})
    answer = {"stage": "A", "seniority": "junior", "role_family": "linux_admin", "skill_match_pct": 70,
              "matched_skills": [], "missing_skills": [], "years_required": None, "degree_required": "no",
              "polish": "not_required", "other_languages": [], "foreigners_signal": False, "foreigners_evidence": "",
              "contract": "uop", "work_mode": "hybrid", "city": "Kraków", "salary": {}, "summary": "s",
              "why_fit": "w", "red_flags": [], "cv_version": "CV-1"}

    class Metered:
        name, model = "openai-luna", "gpt-6-luna"

        def complete(self, messages):
            self.last_usage = {"input_tokens": 1500, "output_tokens": 800, "reasoning_tokens": 640}
            return json.dumps(answer)

    monkeypatch.setattr(run_module, "providers_from_config", lambda llm_config: [Metered()])
    execute(config, profile, no_llm=False, sources=["indeed"], collectors={"indeed": _ok_collector("indeed")})
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    rows = [dict(row) for row in conn.execute("SELECT * FROM llm_calls")]
    calls = conn.execute("SELECT sum(calls) AS n FROM llm_usage").fetchone()["n"]
    conn.close()
    assert len(rows) == calls == 1
    row = rows[0]
    assert (row["provider"], row["model"], row["answered"]) == ("openai-luna", "gpt-6-luna", 1)
    assert (row["input_tokens"], row["output_tokens"], row["reasoning_tokens"]) == (1500, 800, 640)
    assert row["job_id"] and row["day"] and row["ts"]
