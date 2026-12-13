"""GET /api/status: what the JobRadar program's icon by the clock shows."""

from pathlib import Path
from types import SimpleNamespace

from jobradar_panel import app


def _ctx(runs, active=False):
    return SimpleNamespace(
        store=SimpleNamespace(recent_runs=lambda limit: runs[:limit]),
        runner=SimpleNamespace(snapshot=lambda: {"active": active}),
        config=SimpleNamespace(lock_path=Path("/nonexistent/run.lock")),
    )


def test_no_runs_yet():
    data = app.status_data(_ctx([]))
    assert data["running"] is False
    assert data["last_run"] is None
    assert data["app"] == "jobradar"


def test_last_run_with_its_reason():
    run = {
        "run_id": "r1",
        "started_at": "2026-10-20T08:00:00+00:00",
        "finished_at": "2026-10-20T08:40:00+00:00",
        "trigger": "scheduler",
        "status": "partial",
        "sources": [{"source": "linkedin", "query": "noc", "status": "blocked", "error": "HTTP 429"}],
    }
    data = app.status_data(_ctx([run]))
    last = data["last_run"]
    assert last["status"] == "partial"
    assert last["started_at"] == "2026-10-20T08:00:00+00:00"
    assert last["when"]  # the panel's own wording, e.g. "20 Oct 11:30"
    assert "LinkedIn" in last["reason"]


def test_a_run_in_progress():
    assert app.status_data(_ctx([], active=True))["running"] is True


def _run(status, trigger="scheduler", started="2026-10-20T08:00:00+00:00"):
    return {"run_id": started, "started_at": started, "finished_at": None, "trigger": trigger, "status": status, "sources": []}


def test_linkedin_ticks_do_not_count_as_the_last_run():
    # Ticks come every 90 minutes; a 429 on one is not the day's result.
    runs = [_run("partial", "trickle", "2026-10-20T12:00:00+00:00"), _run("ok", "scheduler")]
    data = app.status_data(_ctx(runs))
    assert data["last_run"]["status"] == "ok"
    assert data["last_run"]["trigger"] == "scheduler"


def test_a_run_left_running_is_unfinished_once_nothing_runs():
    # Killed with WSL or by sleep: its row stays "running" until the next run.
    data = app.status_data(_ctx([_run("running")]), run_alive=lambda: False)
    assert data["running"] is False
    assert data["last_run"]["status"] == "unfinished"
    assert data["last_run"]["reason"]


def test_a_run_started_from_the_command_line_counts_as_running():
    data = app.status_data(_ctx([_run("running")]), run_alive=lambda: True)
    assert data["running"] is True
    assert data["last_run"]["status"] == "running"


def test_a_skipped_run_says_why():
    data = app.status_data(_ctx([_run("skipped")]))
    assert "IP" in data["last_run"]["reason"]


def test_run_lock_is_read_without_taking_it(tmp_path):
    lock = tmp_path / "run.lock"
    assert app.lock_holder_alive(lock) is False
    lock.write_text("999999999", encoding="utf-8")
    assert app.lock_holder_alive(lock) is False
    import subprocess
    import sys

    # A process whose command line names jobradar, as `.venv/bin/jobradar run` does.
    run = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "jobradar", "run"])
    try:
        lock.write_text(str(run.pid), encoding="utf-8")
        assert app.lock_holder_alive(lock) is True
    finally:
        run.kill()
        run.wait()
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        lock.write_text(str(other.pid), encoding="utf-8")
        assert app.lock_holder_alive(lock) is False  # a reused pid of another program
    finally:
        other.kill()
        other.wait()


def test_body_takes_the_focus_for_keyboard_scrolling():
    # The body scrolls, so it needs the focus for PageDown / Space before any click.
    assert "document.body.focus" in app.BODY_FOCUS
    assert "tabIndex = -1" in app.BODY_FOCUS
