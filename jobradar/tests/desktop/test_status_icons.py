"""What the radar by the clock shows (the panel's /api/status as a colour and two lines), and
its dot. Plain Python and Pillow: run in WSL and on Windows."""

from __future__ import annotations

import pytest

from jobradar_desktop.status import TIP_CHARS, Color, Status, read_status


def _answer(status="ok", running=False, reason="", when="today 09:55"):
    last = None if status is None else {"status": status, "when": when, "reason": reason, "started_at": "x"}
    return {"app": "jobradar", "running": running, "last_run": last}


def test_panel_not_answering_is_red():
    status = read_status(None)
    assert status.color is Color.RED
    assert status.panel_down
    assert "not answering" in status.headline


def test_an_odd_answer_is_red_but_not_down():
    for odd in ("text", [], {"running": "yes"}, {"app": "other"}):
        status = read_status(odd)
        assert status.color is Color.RED
        assert not status.panel_down


def test_a_run_in_progress_is_blue():
    status = read_status(_answer(running=True))
    assert status.color is Color.BLUE
    assert status.headline == "A run is in progress"
    assert status.detail == "Last run today 09:55, ok"


def test_last_run_ok_is_green():
    status = read_status(_answer())
    assert status.color is Color.GREEN
    assert status.headline == "Last run today 09:55, ok"
    assert status.detail is None


@pytest.mark.parametrize("state", ["partial", "skipped"])
def test_partial_or_skipped_is_yellow_with_its_reason(state):
    status = read_status(_answer(state, reason="LinkedIn rate limited (429)"))
    assert status.color is Color.YELLOW
    assert status.headline == f"Last run today 09:55, {state}"
    assert status.detail == "LinkedIn rate limited (429)"


def test_failed_is_red():
    status = read_status(_answer("failed", reason="internet drop"))
    assert status.color is Color.RED
    assert not status.panel_down


def test_an_unfinished_run_is_yellow():
    # Its row stayed "running" after the computer slept or WSL stopped (the panel says so).
    status = read_status(_answer("unfinished", reason="it stopped without finishing"))
    assert status.color is Color.YELLOW
    assert status.detail == "it stopped without finishing"


def test_blue_only_while_a_run_really_goes():
    assert read_status(_answer("running", running=True)).color is Color.BLUE
    assert read_status(_answer("running", running=False)).color is not Color.BLUE


def test_something_else_answering_on_the_port_is_not_a_crash(monkeypatch):
    import http.client

    from jobradar_desktop import status as module

    def broken(_url, timeout):
        raise http.client.BadStatusLine("garbage")

    monkeypatch.setattr(module._DIRECT, "open", broken)
    assert module.fetch_json("http://127.0.0.1:8765/api/status") is None


def test_no_runs_yet_is_green():
    status = read_status(_answer(None))
    assert status.color is Color.GREEN
    assert status.headline == "No runs yet"


def test_tooltip_is_short_enough_for_windows():
    status = Status(Color.YELLOW, "Last run today 09:55, partial", "x" * 300)
    tip = status.tooltip()
    assert tip.startswith("JobRadar · Last run")
    assert len(tip) <= TIP_CHARS
    assert tip.endswith("…")


def test_tray_icon_has_a_dot_of_each_colour():
    pytest.importorskip("PIL")
    from jobradar_desktop.icons import DOT, TRAY_PNG, tray_with_dot

    assert TRAY_PNG.is_file()
    seen = set()
    for color in Color:
        image = tray_with_dot(color)
        assert image.mode == "RGBA"
        size = image.width
        # The dot's centre, bottom right, has the colour.
        centre = size - round(size * 0.17) - max(1, round(size * 0.05))
        pixel = image.getpixel((centre, centre))[:3]
        assert pixel == tuple(int(DOT[color][i : i + 2], 16) for i in (1, 3, 5))
        seen.add(pixel)
    assert len(seen) == len(Color)
