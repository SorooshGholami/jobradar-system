"""The JobRadar program's link rules and its daily log. Plain Python: run in WSL and on Windows."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from jobradar_desktop.applog import KEEP_DAYS, AppLog
from jobradar_desktop.links import OBSERVER_URL, PANEL_URL, is_observer_address, is_panel_address, navigation, opens_outside


@pytest.mark.parametrize(
    "uri",
    [
        PANEL_URL,
        "http://127.0.0.1:8765",
        PANEL_URL + "pipeline",
        PANEL_URL + "?job=abc",
        "blob:http://127.0.0.1:8765/1f0c",
        OBSERVER_URL,
        OBSERVER_URL + "#runs",
        "about:blank",
        "data:text/html,<p>waiting</p>",
    ],
)
def test_own_pages_stay_in_the_window(uri):
    assert navigation(uri) == "stay"


@pytest.mark.parametrize(
    "uri",
    [
        "https://www.linkedin.com/jobs/view/123",
        "http://example.com/a?b=1&c=2",
        "http://127.0.0.1:5678/",  # n8n: not JobRadar's window
        "http://127.0.0.1:87650/",  # a port that only starts like the panel's
        "http://127.0.0.1:8765.evil.example/",
    ],
)
def test_web_links_go_to_the_browser(uri):
    assert navigation(uri) == "browser"
    assert opens_outside(uri)


@pytest.mark.parametrize(
    "uri",
    ["file:///C:/Windows/System32/calc.exe", "ms-settings:display", "javascript:alert(1)", "https:no-host", "ftp://x/y"],
)
def test_everything_else_is_refused(uri):
    assert navigation(uri) == "block"
    assert not opens_outside(uri)


def test_the_observer_is_not_the_panel():
    assert is_panel_address(PANEL_URL + "sources")
    assert not is_panel_address(OBSERVER_URL)
    assert is_observer_address(OBSERVER_URL + "#runs")
    assert is_observer_address("http://127.0.0.1:8770")
    assert not is_observer_address(PANEL_URL)
    assert not is_observer_address("http://127.0.0.1:87700/")


def test_log_writes_one_file_a_day_and_drops_old_ones(tmp_path):
    day = [date(2026, 11, 2)]
    log = AppLog(tmp_path, today=lambda: day[0], now=lambda: datetime(2026, 11, 2, 9, 5, 7))
    old = tmp_path / f"app-2026-10-{20 - KEEP_DAYS + 2:02d}.log"
    old.write_text("x\n", encoding="utf-8")
    kept = tmp_path / "app-2026-10-20.log"
    kept.write_text("x\n", encoding="utf-8")
    other = tmp_path / "notes.txt"
    other.write_text("x", encoding="utf-8")
    log("info", "started")
    log("error", "boom")
    text = (tmp_path / "app-2026-11-02.log").read_text(encoding="utf-8")
    assert text.splitlines() == ["2026-11-02 09:05:07 INFO    started", "2026-11-02 09:05:07 ERROR   boom"]
    assert not old.exists()
    assert kept.exists() and other.exists()
