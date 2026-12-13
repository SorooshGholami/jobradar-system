"""Days off, LinkedIn's trickle, wall-clock limits and the run lock (asked on 2026-10-17)."""

from datetime import datetime, timedelta, timezone

from jobradar.db import add_source_run, connect, finish_run, migrate, start_run
from jobradar.lock import RunLock
from jobradar.models import RawJob
from jobradar.sources.base import QueryOutcome


def _local(day, hour, minute=0):
    return datetime(2026, 10, day, hour, minute).astimezone()  # 2026-10-15 Thu, 16 Fri, 17 Sat


def _job(source_id, title="Linux Administrator"):
    return RawJob(
        source="linkedin", source_id=f"li-{source_id}", url=f"https://www.linkedin.com/jobs/view/{source_id}",
        title=title, company=f"Company {source_id}", city="Kraków", country="PL",
        description="Linux bash monitoring in Kraków for a hybrid team. We use python.",
    )


def test_days_off_and_the_daily_window(loaded):
    """2026-10-19: the computer is off or asleep from 21:00 to 09:00. Runs start 15 minutes after
    it starts or wakes; no daily run starts from 19:00 and no LinkedIn tick from 20:45."""
    from jobradar.schedule import daily_closed, in_linkedin_quiet, is_day_off, is_ready, linkedin_closed, ready_at, today_slot

    config, _profile = loaded
    assert is_day_off(config, _local(16, 12)) and not is_day_off(config, _local(17, 12))
    assert today_slot(config, _local(17, 12)) == _local(17, 9).astimezone(timezone.utc)
    assert today_slot(config, _local(16, 12)) is None  # Friday is off
    assert not daily_closed(config, _local(17, 18, 59)) and daily_closed(config, _local(17, 19))
    assert not linkedin_closed(config, _local(17, 20, 44)) and linkedin_closed(config, _local(17, 20, 45))
    assert ready_at(config, _local(17, 10)) == _local(17, 10, 15) and ready_at(config, None) is None
    assert not is_ready(config, _local(17, 10), _local(17, 10, 14)) and is_ready(config, _local(17, 10), _local(17, 10, 15))
    assert not in_linkedin_quiet(config, _local(17, 9, 15))  # the ticks wait for the daily run instead


def test_no_automatic_run_on_a_day_off(loaded, monkeypatch):
    """He asked for no run at all on Fridays; Run now still works."""
    import jobradar.pipeline.run as run_module

    config, profile = loaded
    monkeypatch.setattr(run_module, "is_day_off", lambda config, now=None: True)
    called = []

    def collect(queries, config, conn, stop_check):
        called.append(queries)
        return []

    for trigger in ("scheduler", "catch_up", "retry", "trickle"):
        assert run_module.execute(config, profile, trigger=trigger, no_llm=True, sources=["indeed"], collectors={"indeed": collect}) == 0
    assert called == []
    conn = connect(config.data_dir / "jobradar.db", wal=True) if (config.data_dir / "jobradar.db").exists() else None
    assert conn is None or conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 0
    assert run_module.execute(config, profile, trigger="panel", no_llm=True, sources=["indeed"], collectors={"indeed": collect}) == 0
    assert len(called) == 1


def _tick(conn, run_id, started, blocked=False):
    start_run(conn, run_id, "trickle", started.isoformat())
    add_source_run(conn, run_id=run_id, source="linkedin", query="q", fetched=0, new=0,
                   status="blocked" if blocked else "ok", duration_ms=0, error="429" if blocked else None)
    finish_run(conn, run_id, "partial" if blocked else "ok", (started + timedelta(minutes=3)).isoformat())
    conn.commit()


def _daily(conn, day):
    start_run(conn, f"daily-{day}", "scheduler", _local(day, 9, 15).isoformat())
    finish_run(conn, f"daily-{day}", "ok", _local(day, 10).isoformat())
    conn.commit()


def test_ticks_every_90_minutes_with_pauses_after_429s(loaded):
    from jobradar.pipeline.run import trickle_due, trickle_state

    config, _profile = loaded
    config.sources.linkedin.trickle_every_minutes = 90
    jobs, _tracker = migrate(config.data_dir)
    conn = connect(jobs, wal=True)
    _daily(conn, 17)
    assert trickle_due(conn, config, _local(17, 14)) is True  # never ticked
    assert trickle_due(conn, config, _local(16, 14)) is False  # Friday
    _tick(conn, "t1", _local(17, 14))
    assert trickle_due(conn, config, _local(17, 15)) is False
    assert trickle_due(conn, config, _local(17, 15, 31)) is True
    _tick(conn, "t2", _local(17, 15, 31), blocked=True)
    state = trickle_state(conn, config, _local(17, 17))
    assert state["blocked_in_row"] == 1 and state["paused_until"] is not None
    assert trickle_due(conn, config, _local(17, 20, 30)) is False  # 6 h pause
    _daily(conn, 18)
    assert trickle_due(conn, config, _local(18, 10, 1)) is True  # the pause ran out overnight
    _tick(conn, "t3", _local(18, 10, 1), blocked=True)
    _tick(conn, "t4", _local(18, 16, 2), blocked=True)
    assert trickle_state(conn, config, _local(18, 17))["blocked_in_row"] == 3
    _daily(conn, 19)
    assert trickle_due(conn, config, _local(19, 16)) is False  # 24 h after the third
    assert trickle_due(conn, config, _local(19, 16, 3)) is True
    config.sources.linkedin.enabled = False
    assert trickle_state(conn, config, _local(19, 17))["enabled"] is False
    conn.close()


def test_ticks_wait_for_the_computer_the_daily_run_and_the_evening(loaded):
    """2026-10-19: the computer is off from 21:00 to 09:00. A tick races neither the morning's
    start-up nor the daily run, and none starts so late that the computer sleeps in it."""
    from jobradar.pipeline.run import trickle_due, trickle_state

    config, _profile = loaded
    config.sources.linkedin.trickle_every_minutes = 90
    jobs, _tracker = migrate(config.data_dir)
    conn = connect(jobs, wal=True)
    assert trickle_due(conn, config, _local(17, 8, 30)) is False  # before the day's daily run
    assert trickle_due(conn, config, _local(17, 9, 30)) is False
    assert trickle_state(conn, config, _local(17, 9, 30))["reason"] == "after today's daily run"
    start_run(conn, "daily", "scheduler", _local(17, 9, 15).isoformat())
    conn.commit()
    assert trickle_due(conn, config, _local(17, 9, 40)) is False  # it is running
    finish_run(conn, "daily", "ok", _local(17, 10).isoformat())
    conn.commit()
    assert trickle_due(conn, config, _local(17, 10, 5)) is True
    woke = _local(17, 13)
    assert trickle_due(conn, config, _local(17, 13, 10), came_up=woke) is False  # 15 minutes after waking
    state = trickle_state(conn, config, _local(17, 13, 10), came_up=woke)
    assert datetime.fromisoformat(state["next_tick"]) == _local(17, 13, 15) and "15 minutes" in state["reason"]
    assert trickle_due(conn, config, _local(17, 13, 15), came_up=woke) is True
    assert trickle_due(conn, config, _local(17, 20, 45)) is False  # none from 20:45
    assert "20:45" in trickle_state(conn, config, _local(17, 20, 50))["reason"]
    assert trickle_due(conn, config, _local(18, 19, 30)) is True  # up only after 19:00: no daily run, ticks go
    conn.close()


def test_the_daily_state_for_the_observer(loaded):
    from jobradar.pipeline.run import schedule_state

    config, _profile = loaded
    jobs, _tracker = migrate(config.data_dir)
    conn = connect(jobs, wal=True)
    woke = _local(17, 9, 40)
    state = schedule_state(conn, config, _local(17, 9, 45), woke)
    assert state["daily"]["state"] == "waiting" and datetime.fromisoformat(state["daily"]["next_start"]) == _local(17, 9, 55)
    assert datetime.fromisoformat(state["came_up"]) == woke and state["startup_delay_minutes"] == 15
    early = schedule_state(conn, config, _local(17, 8), None)["daily"]
    assert early["state"] == "waiting" and datetime.fromisoformat(early["next_start"]) == _local(17, 9)
    start_run(conn, "d", "scheduler", _local(17, 9, 55).isoformat())
    conn.commit()
    assert schedule_state(conn, config, _local(17, 10), woke)["daily"]["state"] == "running"
    finish_run(conn, "d", "ok", _local(17, 10, 40).isoformat())
    conn.commit()
    done = schedule_state(conn, config, _local(17, 11), woke)["daily"]
    assert done["state"] == "done" and done["started_at"] == _local(17, 9, 55).isoformat()
    friday = schedule_state(conn, config, _local(16, 12), None)["daily"]
    assert friday["state"] == "day_off" and datetime.fromisoformat(friday["next_start"]) == _local(17, 9)
    late = schedule_state(conn, config, _local(18, 19, 30), None)["daily"]
    assert late["state"] == "closed" and datetime.fromisoformat(late["next_start"]) == _local(19, 9)
    conn.close()


def test_the_panel_sees_when_the_computer_wakes(loaded):
    from jobradar_panel.runner import PanelRunner

    config, _profile = loaded
    start = _local(17, 9).astimezone(timezone.utc)
    runner = PanelRunner(config, clock=lambda: start)
    assert runner.came_up == start  # the panel starts when the computer does (logon, wake, unlock)
    runner.note_check(start + timedelta(minutes=1))
    runner.note_check(start + timedelta(minutes=2))
    assert runner.came_up == start  # a minute between checks: awake
    woke = start + timedelta(hours=10)
    runner.note_check(woke)
    assert runner.came_up == woke  # ten hours between two checks: it slept


def test_a_second_daily_run_the_same_day_is_left_out(loaded):
    """The panel starts it once a day; a second "scheduler" run (the retired Windows task, if it
    were installed again) does nothing."""
    import jobradar.pipeline.run as run_module

    config, profile = loaded
    config.schedule.daily_at = "00:00"  # today's slot is past at any hour
    config.schedule.days_off = []
    called = []

    def collect(queries, config, conn, stop_check):
        called.append(queries)
        return []

    for _ in range(2):
        assert run_module.execute(config, profile, trigger="scheduler", no_llm=True, sources=["indeed"],
                                  collectors={"indeed": collect}, country_lookup=lambda: "US") == 0
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    assert conn.execute("SELECT count(*) FROM runs WHERE trigger = 'scheduler'").fetchone()[0] == 1
    assert len(called) == 1
    conn.close()


def test_a_tick_runs_one_search_and_pays_the_llm_for_its_own_finds_only(loaded, monkeypatch):
    import jobradar.pipeline.run as run_module

    config, profile = loaded
    config.sources.linkedin.trickle_every_minutes = 90
    config.sources.linkedin.trickle_queries = 1
    asked = []

    def first(queries, config, conn, stop_check):
        return [QueryOutcome(query=queries[0], jobs=[_job("1", "Linux Administrator")])]

    run_module.execute(config, profile, trigger="cli", no_llm=True, sources=["linkedin"], collectors={"linkedin": first})
    import shutil

    shutil.rmtree(config.data_dir / "backups", ignore_errors=True)  # that run made its own

    class FakeAnalyser:
        def __init__(self, *args, **kwargs):
            self.calls = 0
            self.stopped = False

        def take_usage(self):
            return []

        def analyse(self, prompt):
            asked.append(prompt)
            self.calls += 1
            return {"skill_match_pct": 70, "stage": "A", "summary": "s"}, "fake", "fake-model", "llm"

    monkeypatch.setattr(run_module, "providers_from_config", lambda llm_config: ["fake"])
    monkeypatch.setattr(run_module, "LLMAnalyser", FakeAnalyser)
    config.llm = config.llm.model_copy(update={"enabled": True})
    searched = []

    def tick(queries, config, conn, stop_check):
        searched.append(list(queries))
        return [QueryOutcome(query=queries[0], jobs=[_job("2", "Network Administrator")])]

    assert run_module.execute(config, profile, trigger="trickle", collectors={"linkedin": tick}) == 0
    assert len(searched) == 1 and len(searched[0]) == 1
    assert len(asked) == 1 and "Network Administrator" in asked[0]  # not the stored job 1
    assert not (config.data_dir / "backups").exists()  # no backup after a tick


def test_the_daily_run_leaves_linkedin_to_the_ticks(loaded):
    import jobradar.pipeline.run as run_module

    config, profile = loaded
    config.sources.linkedin.trickle_every_minutes = 90
    called = []

    def collector(name):
        def collect(queries, config, conn, stop_check):
            called.append(name)
            return []

        return collect

    code = run_module.execute(config, profile, trigger="scheduler", no_llm=True,
                              collectors={name: collector(name) for name in ("hexjobs", "devitjobs", "arbeitnow", "jobtech", "cvee", "meetfrank", "relocateme", "eures", "indeed", "linkedin")})
    assert code == 0 and "linkedin" not in called
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    row = conn.execute("SELECT status, error FROM source_runs WHERE source = 'linkedin'").fetchone()
    assert (row["status"], row["error"]) == ("skipped", "trickle")
    conn.close()


def test_a_run_frozen_by_sleep_wraps_up_when_the_computer_wakes(loaded, monkeypatch):
    """2026-10-15/17: a catch-up froze overnight in sleep and carried on 38 hours later. The wall
    clock (not the monotonic one, which stands still in sleep) ends it."""
    import jobradar.pipeline.run as run_module

    config, profile = loaded
    clock = {"now": 1000.0}
    monkeypatch.setattr(run_module, "_wall", lambda: clock["now"])
    called = []

    def sleepy(queries, config, conn, stop_check):
        called.append("hexjobs")
        clock["now"] += 38 * 3600  # the computer slept while this source was collecting
        return [QueryOutcome(query=queries[0], jobs=[])]

    def indeed(queries, config, conn, stop_check):
        called.append("indeed")
        return []

    code = run_module.execute(config, profile, trigger="scheduler", no_llm=True, sources=["hexjobs", "indeed"],
                              collectors={"hexjobs": sleepy, "indeed": indeed})
    assert code == 2 and called == ["hexjobs"]
    conn = connect(config.data_dir / "jobradar.db", wal=True)
    row = conn.execute("SELECT status, error FROM source_runs WHERE source = 'indeed'").fetchone()
    assert (row["status"], row["error"]) == ("skipped", "time limit")
    conn.close()


def test_the_daily_run_waits_for_a_tick_instead_of_giving_up(loaded, monkeypatch):
    import jobradar.pipeline.run as run_module

    config, profile = loaded
    held = RunLock(config.lock_path)
    assert held.acquire()  # a LinkedIn tick is running
    waited = []

    def sleep(seconds):
        waited.append(seconds)
        if len(waited) == 3:
            held.release()  # the tick ends

    monkeypatch.setattr(run_module, "_sleep", sleep)
    assert run_module.execute(config, profile, trigger="scheduler", no_llm=True, sources=["indeed"],
                              collectors={"indeed": lambda q, c, conn, s: []}) == 0
    assert len(waited) == 3
    assert held.acquire()  # released again by the run
    held.release()
    other = RunLock(config.lock_path)
    assert other.acquire()
    assert run_module.execute(config, profile, trigger="trickle", no_llm=True,
                              collectors={"linkedin": lambda q, c, conn, s: []}) == 4  # a tick does not wait
    other.release()


def test_the_panel_starts_a_linkedin_tick_and_writes_its_state(loaded, monkeypatch):
    import json

    import jobradar_panel.runner as runner_module
    from jobradar_panel.runner import PanelRunner

    config, _profile = loaded
    config.sources.linkedin.trickle_every_minutes = 90
    migrate(config.data_dir)
    started = []

    class FakeProc:
        pid = 1
        stderr = []

        def poll(self):
            return 0

        def wait(self):
            return 0

    monkeypatch.setattr(runner_module, "daily_due", lambda *args: False)
    monkeypatch.setattr(runner_module, "catch_up_due", lambda *args: False)
    monkeypatch.setattr(runner_module, "trickle_due", lambda *args: True)
    runner = PanelRunner(config, starter=lambda command: started.append(command) or FakeProc(), country_lookup=lambda: "US")
    assert runner.auto_start() == "trickle"
    assert started[0][-4:] == ["--trigger", "trickle", "--sources", "linkedin"]
    state = json.loads((config.data_dir / "linkedin_trickle.json").read_text(encoding="utf-8"))
    assert state["enabled"] is True and "next_tick" in state
    runner._thread.join(5)
