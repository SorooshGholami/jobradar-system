"""The JobRadar program's glue (``jobradar_desktop/app.py``) with stand-ins for the window,
WebView2 and the radar by the clock: what it does on a close, a request, a link, a navigation,
a status change, and at the start. Windows only (pystray, pywebview, ctypes.windll)."""

from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the program runs on Windows")

from jobradar_desktop import app, channel  # noqa: E402
from jobradar_desktop.links import OBSERVER_URL, PANEL_URL  # noqa: E402
from jobradar_desktop.status import Color, Status  # noqa: E402


class FakeEvent:
    def __init__(self) -> None:
        self.handlers: list[Any] = []

    def __iadd__(self, handler: Any) -> FakeEvent:
        self.handlers.append(handler)
        return self


class FakeIcon:
    """pystray's Icon: a real one registers a window class with Windows, and a second one in
    the same process fails with "Class already exists"."""

    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        self.notes: list[str] = []
        self.icon: Any = None
        self.title = ""
        self.menus = 0

    def notify(self, text: str, title: str) -> None:
        self.notes.append(text)

    def update_menu(self) -> None:
        self.menus += 1

    def stop(self) -> None:
        pass


class FakeWindow:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.native = SimpleNamespace(WindowState="Maximized", Handle=SimpleNamespace(ToInt64=lambda: 0))

    def toggle_fullscreen(self) -> None:
        self.calls.append("toggle")

    def maximize(self) -> None:
        self.calls.append("maximize")

    def destroy(self) -> None:
        self.calls.append("destroy")


class FakeCore:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.Settings = SimpleNamespace(
            AreBrowserAcceleratorKeysEnabled=False, AreDefaultContextMenusEnabled=False, AreDevToolsEnabled=False
        )
        self.NavigationStarting = FakeEvent()
        self.NavigationCompleted = FakeEvent()
        self.ContainsFullScreenElementChanged = FakeEvent()

    def Navigate(self, uri: str) -> None:
        self.calls.append(f"navigate {uri}")


@pytest.fixture
def radar(monkeypatch: pytest.MonkeyPatch) -> Any:
    import pystray

    monkeypatch.setattr(pystray, "Icon", FakeIcon)
    monkeypatch.setattr(app, "_paint_title_bar", lambda *_args: None)
    monkeypatch.setattr(app, "_reset_close_reason", lambda _form: None)
    logged: list[tuple[str, str]] = []
    listener = SimpleNamespace(serve=lambda _handle: None, close=lambda: None)
    program = app.JobRadarApp(lambda level, text: logged.append((level, text)), listener)
    program._window = FakeWindow()
    program._on_ui = lambda job: job()
    program._on_ui_later = lambda job: job()
    program.logged = logged
    return program


def ready(program: Any) -> FakeCore:
    """The window and WebView2 as they are once both exist."""
    program._form_ready.set()
    core = FakeCore()
    program._on_webview_ready(SimpleNamespace(CoreWebView2=core), SimpleNamespace(IsSuccess=True))
    return core


def wait_for(check: Any, seconds: float = 3.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


# Closing


class FakeForm:
    def __init__(self) -> None:
        self.hidden = False

    def Hide(self) -> None:
        self.hidden = True


def test_the_x_hides_the_window(radar: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app, "_session_ending", lambda: False)
    reset: list[Any] = []
    monkeypatch.setattr(app, "_reset_close_reason", reset.append)
    # pywebview asks first and cancels the close; then the program's handler hides.
    assert radar._on_closing() is False
    form, args = FakeForm(), SimpleNamespace(CloseReason="UserClosing", Cancel=True)
    radar._on_form_closing(form, args)
    assert form.hidden
    assert args.Cancel is True
    assert not radar._quitting
    # WinForms keeps "UserClosing" after a cancelled close; left so, Task Manager's later
    # WM_CLOSE would read as the X and only hide the window.
    assert reset == [form]


def test_close_reason_is_set_back_on_a_real_form() -> None:
    import clr  # noqa: F401 (pythonnet, as pywebview loads it)

    clr.AddReference("System.Windows.Forms")
    from System.Reflection import BindingFlags
    from System.Windows.Forms import CloseReason, Form

    form = Form()
    try:
        # Internal on .NET Framework: read and set through reflection.
        prop = form.GetType().GetProperty("CloseReason", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
        prop.GetSetMethod(True).Invoke(form, [CloseReason.UserClosing])
        assert str(prop.GetValue(form)) == "UserClosing"
        app._reset_close_reason(form)
        assert str(prop.GetValue(form)) == "None"
    finally:
        form.Dispose()


@pytest.mark.parametrize("reason", ["WindowsShutDown", "TaskManagerClosing", "ApplicationExitCall", "None"])
def test_any_other_close_goes_through(radar: Any, monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    # Sign-out, shutdown, Task Manager: Windows is never told no.
    monkeypatch.setattr(app, "_session_ending", lambda: False)
    radar._on_closing()
    form, args = FakeForm(), SimpleNamespace(CloseReason=reason, Cancel=True)
    radar._on_form_closing(form, args)
    assert args.Cancel is False
    assert not form.hidden
    # Not marked as quitting: when another program cancels the shutdown, the X still hides.
    assert not radar._quitting
    form2, user = FakeForm(), SimpleNamespace(CloseReason="UserClosing", Cancel=True)
    radar._on_form_closing(form2, user)
    assert form2.hidden


def test_quit_and_a_shutdown_close_for_real(radar: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    radar._quitting = True
    assert radar._on_closing() is True
    radar._quitting = False
    monkeypatch.setattr(app, "_session_ending", lambda: True)
    assert radar._on_closing() is True


def test_quit_request_destroys_the_window(radar: Any) -> None:
    radar._on_request("quit")
    assert radar._quitting
    assert radar._window.calls == ["destroy"]


def test_a_quit_that_cannot_close_the_window_still_ends_the_program(radar: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    # Left alive without its radar and its pipe, nothing could reach it any more.
    def stuck() -> None:
        raise RuntimeError("window never shown")

    radar._window.destroy = stuck
    ended: list[int] = []
    monkeypatch.setattr(app.os, "_exit", ended.append)
    radar.quit()
    assert ended == [0]
    assert any("could not close" in text for _level, text in radar.logged)


# Showing


def test_show_waits_for_the_window_before_touching_dotnet(radar: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    # Calling .NET before WebView2's form exists failed with "No module named System".
    monkeypatch.setattr(app, "FORM_WAIT_SECONDS", 0.2)
    touched: list[str] = []
    radar._on_ui = lambda job: touched.append("ui")
    radar.show()
    assert touched == []
    assert any("not ready" in text for _level, text in radar.logged)


def test_show_brings_the_window_up_then_goes_to_the_panel(radar: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    core = ready(radar)
    order: list[str] = []
    monkeypatch.setattr(radar, "_bring_up", lambda: order.append("up"))
    monkeypatch.setattr(app, "fetch_json", lambda _url: {"app": "jobradar"})
    radar.show()
    assert order == ["up"]
    assert core.calls == [f"navigate {PANEL_URL}"]


def test_observer_request_opens_the_observer_in_the_window(radar: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    core = ready(radar)
    monkeypatch.setattr(radar, "_bring_up", lambda: None)
    radar._showing_own = True
    radar._on_request("observer")
    assert core.calls == [f"navigate {OBSERVER_URL}"]


def test_show_leaves_a_page_that_already_shows_the_panel(radar: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    core = ready(radar)
    monkeypatch.setattr(radar, "_bring_up", lambda: None)
    radar._showing_own = True
    radar.show()
    assert core.calls == []


# WebView2


def test_webview_ready_turns_on_keys_and_menu_not_devtools(radar: Any) -> None:
    core = ready(radar)
    assert core.Settings.AreBrowserAcceleratorKeysEnabled is True
    assert core.Settings.AreDefaultContextMenusEnabled is True
    assert core.Settings.AreDevToolsEnabled is False
    assert core.NavigationStarting.handlers and core.ContainsFullScreenElementChanged.handlers
    assert radar._core is core


def test_a_failed_webview_is_logged(radar: Any) -> None:
    radar._on_webview_ready(SimpleNamespace(), SimpleNamespace(IsSuccess=False, InitializationException="nope"))
    assert radar._core is None
    assert ("error", "WebView2 did not start: nope") in radar.logged


def _navigate(radar: Any, uri: str) -> SimpleNamespace:
    args = SimpleNamespace(Uri=uri, Cancel=False)
    radar._on_navigation(None, args)
    return args


def test_navigation_guard(radar: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(app.webbrowser, "open", lambda uri: opened.append(uri))
    assert _navigate(radar, PANEL_URL + "pipeline").Cancel is False
    assert _navigate(radar, OBSERVER_URL).Cancel is False
    assert _navigate(radar, "https://www.linkedin.com/jobs/view/1").Cancel is True
    assert wait_for(lambda: opened == ["https://www.linkedin.com/jobs/view/1"])
    assert _navigate(radar, "file:///C:/Windows/notepad.exe").Cancel is True
    assert opened == ["https://www.linkedin.com/jobs/view/1"]
    assert any(level == "warning" and "refused" in text for level, text in radar.logged)


def test_links_with_a_target_go_to_the_browser_only_when_they_are_web_links(radar: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    stayed: list[str] = []
    monkeypatch.setattr(app.webbrowser, "open", lambda uri: opened.append(uri) or True)
    browser = app._SafeBrowser(radar._log, stay=stayed.append)
    assert browser.open("https://justjoin.it/offers/x") is True
    assert browser.open("ms-settings:privacy") is False
    assert browser.open(OBSERVER_URL + "#kits") is True
    assert opened == ["https://justjoin.it/offers/x"]
    assert stayed == [OBSERVER_URL + "#kits"]


def test_navigation_completed_tracks_jobradars_own_pages(radar: Any) -> None:
    done = SimpleNamespace(IsSuccess=True, WebErrorStatus="Unknown")
    radar._on_navigation_completed(SimpleNamespace(Source=PANEL_URL), done)
    assert radar._showing_own
    radar._on_navigation_completed(SimpleNamespace(Source=OBSERVER_URL), done)
    assert radar._showing_own
    radar._on_navigation_completed(SimpleNamespace(Source="data:text/html,waiting"), done)
    assert not radar._showing_own
    radar._showing_own = True
    # A link sent to the browser cancels the navigation: the page stays as it was.
    cancelled = SimpleNamespace(IsSuccess=False, WebErrorStatus="OperationCanceled")
    radar._on_navigation_completed(SimpleNamespace(Source=PANEL_URL), cancelled)
    assert radar._showing_own
    # The panel down while reloading: an error page, so the next look brings the panel back.
    radar._on_navigation_completed(SimpleNamespace(Source=PANEL_URL), SimpleNamespace(IsSuccess=False, WebErrorStatus="ConnectionAborted"))
    assert not radar._showing_own


def test_full_screen_and_back_keeps_maximized(radar: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    painted: list[int] = []
    monkeypatch.setattr(app, "_paint_title_bar", lambda *args: painted.append(args))
    radar._on_fullscreen(SimpleNamespace(ContainsFullScreenElement=True), None)
    assert wait_for(lambda: radar._window.calls == ["toggle"])
    radar._on_fullscreen(SimpleNamespace(ContainsFullScreenElement=False), None)
    assert wait_for(lambda: radar._window.calls == ["toggle", "toggle", "maximize"])
    # The title bar is painted again after full screen, in the page's colours.
    assert painted == [(0, app.SKY)]


# The radar by the clock


def test_first_status_is_quiet_and_changes_notify_only_for_trouble(radar: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app, "tray_with_dot", lambda color: f"icon-{color.value}")
    radar._apply(Status(Color.RED, "The panel is not answering", panel_down=True))
    assert radar._icon.icon == "icon-red"
    assert radar._icon.notes == []  # at logon the panel may not be up yet
    radar._apply(Status(Color.GREEN, "Last run today 09:55, ok"))
    radar._apply(Status(Color.BLUE, "A run is in progress"))
    assert radar._icon.notes == []
    radar._apply(Status(Color.YELLOW, "Last run today 10:40, partial", "LinkedIn rate limited (429)"))
    assert radar._icon.notes == ["Last run today 10:40, partial\nLinkedIn rate limited (429)"]
    assert radar._icon.icon == "icon-yellow"
    assert radar._icon.title.startswith("JobRadar · Last run today 10:40")


def test_one_missed_look_is_not_yet_a_down_panel(radar: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    # Right after a wake the panel's keepalive needs a few seconds.
    monkeypatch.setattr(app, "tray_with_dot", lambda color: f"icon-{color.value}")
    answers = [{"app": "jobradar", "running": False, "last_run": None}, None, None]
    monkeypatch.setattr(app, "fetch_json", lambda _url: answers.pop(0))
    radar._check_once()
    assert radar._status.color is Color.GREEN
    radar._check_once()
    assert radar._status.color is Color.GREEN
    radar._check_once()
    assert radar._status.panel_down
    assert radar._icon.notes == ["The panel is not answering"]


def test_check_goes_back_to_the_panel_once_it_answers(radar: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app, "tray_with_dot", lambda color: color)
    monkeypatch.setattr(app, "fetch_json", lambda _url: {"app": "jobradar", "running": False, "last_run": None})
    radar._check_once()  # before WebView2: nothing to navigate, nothing logged
    assert radar.logged == []
    core = ready(radar)
    radar._check_once()
    assert core.calls == [f"navigate {PANEL_URL}"]


def test_menu_jobs_run_off_the_menu_thread(radar: Any) -> None:
    # A job that waits on the window must not hold up pystray's menu (evaluate_js did).
    started = threading.Event()
    release = threading.Event()

    def slow() -> None:
        started.set()
        release.wait(5)

    began = time.monotonic()
    radar._later(slow)()
    assert time.monotonic() - began < 0.5
    assert started.wait(2)
    release.set()


def test_title_bar_is_painted_again_after_a_theme_change(radar: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    # pywebview rewrites the dark-mode attribute when Windows' settings change.
    painted: list[int] = []
    monkeypatch.setattr(app, "_paint_title_bar", lambda *args: painted.append(args))
    radar._on_preferences(None, None)
    assert painted == [(0, app.NIGHT)]


def test_title_bar_follows_the_page(radar: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    # Both the panel and observer use the unified Midnight Neon dark title bar.
    painted: list[tuple] = []
    monkeypatch.setattr(app, "_paint_title_bar", lambda *args: painted.append(args))
    done = SimpleNamespace(IsSuccess=True, WebErrorStatus="Unknown")
    radar._on_navigation_completed(SimpleNamespace(Source=PANEL_URL + "pipeline"), done)
    assert painted == []  # already night
    radar._on_navigation_completed(SimpleNamespace(Source=OBSERVER_URL), done)
    assert painted == []  # same unified night bar
    radar._on_preferences(None, None)
    assert painted[-1] == (0, app.NIGHT)
    radar._on_navigation_completed(SimpleNamespace(Source=PANEL_URL), done)
    assert app.title_colours_for(PANEL_URL) == app.NIGHT
    assert app.title_colours_for(OBSERVER_URL) == app.NIGHT
    count = len(painted)
    radar._on_navigation_completed(SimpleNamespace(Source=OBSERVER_URL), SimpleNamespace(IsSuccess=False, WebErrorStatus="ConnectionAborted"))
    assert len(painted) == count  # an error page keeps the colours it had


def test_start_the_panel_once_at_a_time(radar: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app, "START_CHECK_SECONDS", 0.5)
    started: list[list[str]] = []
    monkeypatch.setattr(app.subprocess, "Popen", lambda command, **options: started.append(command))
    first = threading.Thread(target=radar._start_panel)
    first.start()
    assert wait_for(lambda: len(started) == 1)
    radar._start_panel()  # a second click while the first start is under way
    first.join(3)
    assert len(started) == 1
    assert radar._wake.is_set()


def test_start_the_panel_runs_the_keepalive_command_without_a_window(radar: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app, "START_CHECK_SECONDS", 0)
    started: list[tuple[list[str], dict]] = []
    monkeypatch.setattr(app.subprocess, "Popen", lambda command, **options: started.append((command, options)))
    radar._start_panel()
    command, options = started[0]
    assert command[:3] == ["wsl.exe", "-d", "Debian"]
    assert command[-1] == "exec bash ~/jobradar-system/jobradar/windows/panel.sh"
    assert options["creationflags"] & app.subprocess.CREATE_NO_WINDOW
    assert radar._icon.notes == ["Starting the panel…"]


# Start


def test_arguments() -> None:
    assert app.parse([]).hidden is False
    assert app.parse(["--hidden"]).hidden is True
    assert app.parse(["--quit"]).quit is True
    with pytest.raises(SystemExit):
        app.parse(["--hidden", "--quit"])


def test_quit_asks_the_running_program(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(channel, "send", lambda word: sent.append(word) or True)
    with pytest.raises(SystemExit) as ended:
        app.main(["--quit"])
    assert ended.value.code == 0 and sent == ["quit"]
    monkeypatch.setattr(channel, "send", lambda word: False)
    with pytest.raises(SystemExit) as ended:
        app.main(["--quit"])
    assert ended.value.code == 1


def test_a_second_start_hands_over_and_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(channel, "send", lambda word: sent.append(word) or True)
    monkeypatch.setattr(app, "JobRadarApp", lambda *_a, **_k: pytest.fail("a second program started"))
    app.main([])
    app.main(["--hidden"])
    assert sent == ["show", "ping"]
