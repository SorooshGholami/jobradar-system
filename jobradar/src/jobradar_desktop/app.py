"""The JobRadar program: the panel's window and the radar by the clock.

Threads: pywebview runs the window (WinForms and WebView2) on a .NET thread of its own, and the
Python main thread waits in ``webview.start``; WinForms and WebView2 objects are touched only on
the window's thread (``_on_ui``, or in their own event handlers), and only once the form exists
(``_form_ready``: calling .NET before that fails with "No module named System"). The radar
(pystray) runs its own thread; one thread reads the panel's status every ``POLL_SECONDS``; one
answers a second start (``channel``); every menu job runs in a thread of its own, so the menu
never waits on the window.

Closing the window hides it; Quit in the radar's menu ends the program, and so does Windows when
it shuts down or signs out, and Task Manager. None of it touches the panel or its runs.
Errors go to ``%USERPROFILE%\\.jobradar-desktop\\logs\\app-YYYY-MM-DD.log``.
"""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import subprocess
import sys
import threading
import time
import webbrowser
from collections.abc import Callable
from typing import Any, NamedTuple

from jobradar_desktop import channel
from jobradar_desktop.applog import AppLog
from jobradar_desktop.icons import APP_ICO, tray_with_dot
from jobradar_desktop.links import OBSERVER_URL, PANEL_URL, is_observer_address, is_own_address, navigation, opens_outside
from jobradar_desktop.paths import LOGS, WEBVIEW
from jobradar_desktop.status import STATUS_URL, Color, Status, fetch_json, read_status

TITLE = "JobRadar"
APP_ID = "JobRadar.Desktop"
POLL_SECONDS = 30
# How long a request from the menu or a second start waits for the window to exist.
FORM_WAIT_SECONDS = 20.0
# A look after "Start the panel": the panel takes a few seconds to answer.
START_CHECK_SECONDS = 15.0
# Windows keeps 255 characters of a notification.
NOTE_CHARS = 255
# The panel in WSL, as JobRadar.cmd and the panel's keepalive task start it, with no window.
# wsl.exe directly with CREATE_NO_WINDOW: the tasks' "conhost.exe --headless" ends the command at
# once when its input is redirected, as it is from this windowless program (tried 2026-11-02).
PANEL_START = ["wsl.exe", "-d", "Debian", "--", "bash", "-lc", "exec bash ~/jobradar-system/jobradar/windows/panel.sh"]

_SW_RESTORE = 9
_SM_SHUTTINGDOWN = 0x2000
# The title bar in the colours of the page it shows, so it reads as part of the page (Windows 11;
# Windows 10 takes only the dark mode). DwmSetWindowAttribute names.
_DWM_DARK_MODE = 20
_DWM_BORDER = 34
_DWM_CAPTION = 35
_DWM_TEXT = 36


class TitleColours(NamedTuple):
    dark: bool  # white caption buttons
    caption: str
    text: str
    border: str


# Unified Midnight Neon night colours shared by both JobRadar Panel and Observer (--night-100, --ink).
NIGHT = TitleColours(True, "#0c0e1a", "#f4f6ff", "#0c0e1a")
SKY = NIGHT


def title_colours_for(uri: str) -> TitleColours:
    return NIGHT if is_observer_address(uri) else SKY


_WAITING_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>JobRadar</title><style>
body{margin:0;min-height:100vh;display:grid;place-items:center;
background:#0c0e1a;
background-image:radial-gradient(38rem 30rem at 8% 6%,rgba(138,143,255,.28),transparent 70%),
radial-gradient(34rem 28rem at 94% 40%,rgba(255,179,220,.18),transparent 70%);
color:#f4f6ff;font:15px/1.6 "Segoe UI",system-ui,sans-serif}
main{max-width:520px;padding:28px 32px;border-radius:18px;background:rgba(20,23,41,.78);border:1px solid rgba(226,234,255,.15)}
h1{font-size:20px;margin:0 0 8px;color:#f4f6ff}p{color:#9aa3c7;margin:8px 0}b{color:#f4f6ff}</style></head><body><main>
<h1>The panel is not answering</h1>
<p>It runs inside WSL and starts by itself at logon, unlock and wake.</p>
<p>To start it now: the radar by the clock, <b>Start the panel</b>. This window shows the
panel by itself as soon as it answers.</p>
</main></body></html>"""


class JobRadarApp:
    def __init__(self, log: Callable[[str, str], None], listener: Any) -> None:
        import pystray
        import webview

        self._log = log
        self._listener = listener
        self._webview = webview
        self._quitting = False
        self._fullscreen = False
        self._was_maximized = False
        # The window shows one of JobRadar's pages (not the waiting page or an error page).
        self._showing_own = False
        self._navigating = False
        self._core: Any = None
        self._form_ready = threading.Event()
        self._title = SKY
        self._status = Status(Color.BLUE, "Reading the panel…")
        self._shown_color: Color | None = None
        self._misses = 0
        self._wake = threading.Event()
        self._starting = threading.Lock()
        self._icon = pystray.Icon("jobradar", tray_with_dot(Color.BLUE), self._status.tooltip(), menu=self._menu(pystray))
        webview.settings["ALLOW_DOWNLOADS"] = True
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
        self._window: Any = None

    # Start and end

    def run(self, *, hidden: bool) -> None:
        """Until the window is destroyed (Quit, sign-out, shutdown)."""
        answering = fetch_json(STATUS_URL) is not None
        self._window = self._webview.create_window(
            TITLE,
            url=PANEL_URL if answering else None,
            html=None if answering else _WAITING_PAGE,
            # Opens maximized; this is its size when restored.
            width=1280,
            height=800,
            min_size=(960, 640),
            maximized=True,
            hidden=hidden,
            text_select=True,
            background_color="#0c0e1a",
        )
        self._window.events.closing += self._on_closing
        self._window.events.before_show += self._on_before_show
        self._icon.run_detached()
        threading.Thread(target=self._listener.serve, args=(self._guarded(self._on_request),), daemon=True).start()
        threading.Thread(target=self._watch, daemon=True).start()
        WEBVIEW.mkdir(parents=True, exist_ok=True)
        self._log("info", f"started{' by the clock' if hidden else ''}")
        # WebView2 only: the link and navigation guards are written for it.
        self._webview.start(gui="edgechromium", private_mode=False, storage_path=str(WEBVIEW), icon=str(APP_ICO))
        # The window is gone: the program ends.
        self._end()
        self._log("info", "ended")

    def quit(self) -> None:
        """The window closes for real; ``run`` then takes the radar and the pipe away. If the
        window cannot be closed, the program ends anyway: left alive without its radar and its
        pipe, nothing could reach it any more."""
        self._quitting = True
        self._wake.set()
        if self._window is None:
            return
        try:
            self._window.destroy()
        except Exception as exc:  # noqa: BLE001
            self._log("error", f"could not close the window ({type(exc).__name__}: {exc}); ending")
            self._end()
            os._exit(0)

    def _end(self) -> None:
        self._quitting = True
        self._wake.set()
        self._icon.stop()
        self._listener.close()

    def _on_closing(self) -> bool:
        """pywebview's question: close for real only on Quit or when Windows shuts down.
        Otherwise ``_on_form_closing`` hides the window."""
        return self._quitting or _session_ending()

    def _on_form_closing(self, sender: Any, args: Any) -> None:
        """WinForms' close, after pywebview's own handler has asked ``_on_closing``. Only a
        close the person made (the X, Alt+F4: CloseReason UserClosing) hides the window; any
        other (sign-out, shutdown, Task Manager) goes through, so Windows is never told no."""
        if self._quitting:
            return
        if str(args.CloseReason) == "UserClosing":
            if args.Cancel:
                sender.Hide()
                # WinForms (.NET Framework) keeps the reason after a cancelled close: Task
                # Manager's WM_CLOSE later would read as the X and only hide the window.
                _reset_close_reason(sender)
            return
        # Not marked as quitting: when another program cancels the shutdown, the X still hides.
        args.Cancel = False

    def _on_request(self, word: str) -> None:
        if word == "show":
            self.show()
        elif word == "observer":
            self.show(OBSERVER_URL)
        elif word == "quit":
            self.quit()

    # The window

    def show(self, address: str | None = None) -> None:
        """The window up and in front first, then on ``address``; on the panel when it shows
        no page of JobRadar's (the waiting page, an error page) and the panel answers."""
        if not self._form_ready.wait(FORM_WAIT_SECONDS):
            self._log("warning", "the window is not ready yet; request dropped")
            return
        self._on_ui(self._bring_up)
        answering = self._showing_own or fetch_json(STATUS_URL) is not None
        self._on_ui(lambda: self._go(address, answering=answering))

    def _go(self, address: str | None, *, answering: bool) -> None:
        """On the window's thread; never waits for the page."""
        core = self._core
        if core is None:
            return
        if address is not None:
            core.Navigate(address)
        elif not self._showing_own and answering and not self._navigating:
            core.Navigate(PANEL_URL)

    def _bring_up(self) -> None:
        """Shown, out of the taskbar if minimized (to its size before), in front."""
        form = self._window.native
        form.Show()
        handle = ctypes.c_void_p(form.Handle.ToInt64())
        if ctypes.windll.user32.IsIconic(handle):
            ctypes.windll.user32.ShowWindow(handle, _SW_RESTORE)
        form.Activate()

    def _on_ui(self, job: Callable[[], None]) -> None:
        """Run ``job`` on the window's thread (WinForms and WebView2 need it)."""
        from System import Action as NetAction  # pythonnet, loaded by pywebview

        self._window.native.Invoke(NetAction(job))

    def _on_ui_later(self, job: Callable[[], None]) -> None:
        """Run ``job`` on the window's thread after what it is doing now (never waits)."""
        from System import Action as NetAction

        self._window.native.BeginInvoke(NetAction(job))

    def _on_preferences(self, _sender: Any, _args: Any) -> None:
        """Windows' settings changed: pywebview has just set the title bar's dark mode by the
        Windows theme, so it is painted in the panel's sky again, after pywebview's handler."""
        self._on_ui_later(self._repaint_title_bar)

    def _on_before_show(self) -> None:
        """On the window's thread, after the form and its WebView2 control exist and before
        any page (also for a hidden start): the guards go in first."""
        # pywebview opens a link with a target (target="_blank") through its module's
        # ``webbrowser``: web addresses only, JobRadar's own pages in the window.
        edge = sys.modules.get("webview.platforms.edgechromium")
        if edge is not None:
            edge.webbrowser = _SafeBrowser(self._log, stay=self._stay)  # type: ignore[attr-defined]
        form = self._window.native
        form.FormClosing += self._on_form_closing
        form.webview.CoreWebView2InitializationCompleted += self._on_webview_ready
        _paint_title_bar(form.Handle.ToInt64(), self._title)
        from Microsoft.Win32 import SystemEvents  # pythonnet, loaded by pywebview

        SystemEvents.UserPreferenceChanged += self._on_preferences
        self._form_ready.set()

    def _stay(self, address: str) -> None:
        core = self._core
        if core is not None:
            core.Navigate(address)

    def _on_webview_ready(self, sender: Any, args: Any) -> None:
        """After pywebview's own handler: the navigation guard, then the browser keys (Ctrl+F,
        F5, Ctrl+P, zoom) and the right-click menu back on; DevTools stay off. A full-screen
        element fills the screen."""
        if not args.IsSuccess:
            self._log("error", f"WebView2 did not start: {args.InitializationException}")
            return
        core = sender.CoreWebView2
        core.NavigationStarting += self._on_navigation
        core.NavigationCompleted += self._on_navigation_completed
        core.ContainsFullScreenElementChanged += self._on_fullscreen
        core.Settings.AreBrowserAcceleratorKeysEnabled = True
        core.Settings.AreDefaultContextMenusEnabled = True
        self._core = core

    def _on_navigation(self, _sender: Any, args: Any) -> None:
        uri = str(args.Uri)
        where = navigation(uri)
        if where == "stay":
            self._navigating = True
            return
        args.Cancel = True
        if where == "browser":
            # Off the window's thread: the browser may take a moment to start.
            threading.Thread(target=webbrowser.open, args=(uri,), daemon=True).start()
        else:
            self._log("warning", f"refused to open {uri[:200]}")

    def _on_navigation_completed(self, sender: Any, args: Any) -> None:
        self._navigating = False
        if not args.IsSuccess and str(args.WebErrorStatus) == "OperationCanceled":
            return  # the guard sent it to the browser: the page stays as it was
        source = str(sender.Source)
        self._showing_own = bool(args.IsSuccess) and is_own_address(source)
        if args.IsSuccess and title_colours_for(source) != self._title:
            # The observer's night, the panel's sky (on the window's thread: its own event).
            self._title = title_colours_for(source)
            self._repaint_title_bar()

    def _repaint_title_bar(self) -> None:
        """On the window's thread."""
        _paint_title_bar(self._window.native.Handle.ToInt64(), self._title)

    def _on_fullscreen(self, sender: Any, _args: Any) -> None:
        wanted = bool(sender.ContainsFullScreenElement)
        if wanted == self._fullscreen:
            return
        self._fullscreen = wanted
        if wanted:
            self._was_maximized = str(self._window.native.WindowState) == "Maximized"
        threading.Thread(target=self._guarded(self._set_fullscreen), args=(wanted, self._was_maximized), daemon=True).start()

    def _set_fullscreen(self, wanted: bool, was_maximized: bool) -> None:
        self._window.toggle_fullscreen()
        if not wanted:
            # The title bar is back: in the panel's colours again.
            self._on_ui(self._repaint_title_bar)
            if was_maximized:
                # pywebview comes back from full screen as a normal window.
                self._window.maximize()

    # The radar by the clock

    def _later(self, job: Callable[[], None]) -> Callable[..., None]:
        """A menu action: ``job`` in a thread of its own, so pystray's menu never waits."""
        return lambda *_args: threading.Thread(target=self._guarded(job), daemon=True).start()

    def _menu(self, pystray: Any) -> Any:
        item, menu = pystray.MenuItem, pystray.Menu
        return menu(
            item("Open JobRadar", self._later(self.show), default=True),
            item("Open the observer", self._later(lambda: self.show(OBSERVER_URL))),
            menu.SEPARATOR,
            item(lambda _: self._status.headline, None, enabled=False),
            item(
                lambda _: self._status.menu_detail() or "",
                None,
                enabled=False,
                visible=lambda _: self._status.detail is not None,
            ),
            item("Start the panel", self._later(self._start_panel), visible=lambda _: self._status.panel_down),
            menu.SEPARATOR,
            item("Open the logs folder", self._later(self._open_logs)),
            menu.SEPARATOR,
            item("Quit JobRadar (the panel keeps running)", self._later(self.quit)),
        )

    def _watch(self) -> None:
        while not self._quitting:
            try:
                self._check_once()
            except Exception as exc:  # noqa: BLE001 (the radar keeps watching)
                self._log("error", f"status: {type(exc).__name__}: {exc}")
            self._wake.wait(POLL_SECONDS)
            self._wake.clear()

    def _check_once(self) -> None:
        """The radar's colour, and the panel back in the window once it answers (after the
        waiting page, or an error page from a reload while it was down). One missed look is
        not yet a down panel: right after a wake its keepalive needs a few seconds."""
        answer = fetch_json(STATUS_URL)
        status = read_status(answer)
        if status.panel_down:
            self._misses += 1
            if self._misses < 2 and self._shown_color is not None:
                return
        else:
            self._misses = 0
        self._apply(status)
        # Only once WebView2 is ready: the first look comes before the window exists.
        if answer is not None and not self._showing_own and self._core is not None:
            self._on_ui(lambda: self._go(None, answering=True))

    def _apply(self, status: Status) -> None:
        previous = self._status
        self._status = status
        if status.color != self._shown_color:
            self._icon.icon = tray_with_dot(status.color)
            # Not at the start (at logon the panel may not answer yet), and only for trouble.
            if self._shown_color is not None and status.color in (Color.YELLOW, Color.RED):
                self._notify(status.headline + (f"\n{status.detail}" if status.detail else ""))
            self._shown_color = status.color
        if status != previous:
            self._icon.title = status.tooltip()
            self._icon.update_menu()

    def _notify(self, text: str) -> None:
        try:
            self._icon.notify(text[:NOTE_CHARS], "JobRadar")
        except Exception as exc:  # noqa: BLE001 (a notification is never worth a crash)
            self._log("warning", f"notification not shown: {exc}")

    def _guarded(self, job: Callable[..., None]) -> Callable[..., None]:
        """``job`` with its errors written to the log instead of lost in a thread."""

        def run(*args: Any) -> None:
            try:
                job(*args)
            except Exception as exc:  # noqa: BLE001
                self._log("error", f"{getattr(job, '__name__', 'job')}: {type(exc).__name__}: {exc}")

        return run

    # The menu's jobs

    def _start_panel(self) -> None:
        """In a menu job's thread (a daemon). A second click while the panel is starting does
        nothing; after ``START_CHECK_SECONDS`` the radar looks again."""
        if not self._starting.acquire(blocking=False):
            return
        try:
            self._notify("Starting the panel…")
            subprocess.Popen(
                PANEL_START,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self._log("info", "panel start asked")
            time.sleep(START_CHECK_SECONDS)
            self._wake.set()
        finally:
            self._starting.release()

    def _open_logs(self) -> None:
        LOGS.mkdir(parents=True, exist_ok=True)
        os.startfile(LOGS)  # type: ignore[attr-defined]


class _SafeBrowser:
    """What pywebview's WebView2 window uses to open a link with a target (``target="_blank"``):
    web addresses go to the browser, JobRadar's own pages stay in the window, anything else is
    refused."""

    def __init__(self, log: Callable[[str, str], None], *, stay: Callable[[str], None]) -> None:
        self._log = log
        self._stay = stay

    def open(self, url: str, *_args: Any, **_kwargs: Any) -> bool:
        if is_own_address(url):
            self._stay(url)
            return True
        if opens_outside(url):
            return webbrowser.open(url)
        self._log("warning", f"refused to open {url[:200]}")
        return False


def _colorref(colour: str) -> int:
    """#rrggbb as Windows takes it: 0x00BBGGRR."""
    red, green, blue = (int(colour[index : index + 2], 16) for index in (1, 3, 5))
    return red | green << 8 | blue << 16


def _set_dwm_attribute(window: int, name: int, value: int) -> None:
    """One window attribute; an older Windows that does not know it says so and nothing
    changes."""
    data = ctypes.c_int(value)
    ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(window), name, ctypes.byref(data), ctypes.sizeof(data))


def _paint_title_bar(window: int, colours: TitleColours) -> None:
    """The title bar and the edge in the page's colours, whatever the Windows theme."""
    _set_dwm_attribute(window, _DWM_DARK_MODE, int(colours.dark))
    _set_dwm_attribute(window, _DWM_CAPTION, _colorref(colours.caption))
    _set_dwm_attribute(window, _DWM_TEXT, _colorref(colours.text))
    _set_dwm_attribute(window, _DWM_BORDER, _colorref(colours.border))


def _reset_close_reason(form: Any) -> None:
    """Set a WinForms form's CloseReason back to None (its setter is internal)."""
    from System.Reflection import BindingFlags
    from System.Windows.Forms import CloseReason

    flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic
    form.GetType().GetProperty("CloseReason", flags).GetSetMethod(True).Invoke(form, [getattr(CloseReason, "None")])


def _session_ending() -> bool:
    """Windows is signing out or shutting down."""
    return bool(ctypes.windll.user32.GetSystemMetrics(_SM_SHUTTINGDOWN))


class _LogHandler(logging.Handler):
    """pywebview's and pystray's warnings into the program's log file."""

    def __init__(self, log: Callable[[str, str], None]) -> None:
        super().__init__(logging.WARNING)
        self._daily = log

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._daily(record.levelname.lower(), f"{record.name}: {self.format(record)}")
        except Exception:  # noqa: BLE001
            self.handleError(record)


def parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m jobradar_desktop", description=TITLE)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--hidden", action="store_true", help="start by the clock, no window (logon)")
    group.add_argument("--quit", action="store_true", help="end the running program")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse(argv)
    if args.quit:
        raise SystemExit(0 if channel.send("quit") else 1)
    word = "ping" if args.hidden else "show"
    # This start was the person's click: let the running program come to the front.
    ctypes.windll.user32.AllowSetForegroundWindow(-1)
    if channel.send(word):
        return
    log = AppLog(LOGS)
    try:
        listener = channel.Channel()
    except PermissionError:
        # Started at the same moment as another: hand over to that one.
        channel.send(word)
        return
    except OSError as exc:
        log("error", f"could not listen for a second start: {exc}")
        return
    if sys.stderr is None or sys.stdout is None:
        # pythonw: no console. Stray output goes nowhere instead of failing.
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    logging.getLogger().addHandler(_LogHandler(log))
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    try:
        JobRadarApp(log, listener).run(hidden=args.hidden)
    except Exception as exc:
        log("error", f"the program stopped: {type(exc).__name__}: {exc}")
        raise
