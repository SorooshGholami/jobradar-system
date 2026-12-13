"""NiceGUI panel. Binds to 127.0.0.1 and exposes GET /healthz."""

from __future__ import annotations

import secrets
import threading
import time
from pathlib import Path

from fastapi.responses import JSONResponse
from nicegui import app, ui

from jobradar import __version__
from jobradar.config import load_config, load_dotenv, load_profile
from jobradar.db import migrate
from jobradar.logging_setup import log_event
from jobradar_panel.layout import PanelContext, local_time
from jobradar_panel.pages import dashboard, hub, inbox, pipeline, settings, sources
from jobradar_panel.store import run_reason

_ctx: PanelContext | None = None
# How often the panel checks for the daily run, a LinkedIn tick or a retry. A minute (1.16.0, was
# 10): the daily run starts 15 minutes after the computer comes up, and with 10 the 90-minute
# ticks came every 100 (the check fell a second before each tick was due).
WATCH_SECONDS = 60


THEME = Path(__file__).resolve().parent / "theme"
# Made by tools/logo/radar_icons.py from the drawing in tools/logo/radar_mark.py.
FAVICON = THEME / "logo" / "jobradar.ico"


# The body scrolls, not the window (jobradar.css, "Scrollbars"), and Chromium scrolls with the
# keyboard (PageDown, Space, End) only the scroller that holds the focus: without a click first
# the keys did nothing. The body takes the focus as the page loads (tried in WebView2: PageDown
# 882 px, End to the bottom); an input that focuses itself later still wins.
BODY_FOCUS = """<script>
document.addEventListener("DOMContentLoaded", () => {
  document.body.tabIndex = -1;
  if (!document.activeElement || document.activeElement === document.body) document.body.focus({preventScroll: true});
});
</script>"""


def healthz():
    return {"app": "jobradar", "version": __version__}


def manifest_data() -> dict:
    icons = [
        {"src": f"/jobradar-theme/logo/jobradar-{size}.png", "sizes": f"{size}x{size}", "type": "image/png"}
        for size in (192, 512)
    ]
    return {
        "name": "JobRadar",
        "short_name": "JobRadar",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#0c0e1a",
        "theme_color": "#0c0e1a",
        "icons": icons,
    }


def manifest():
    return JSONResponse(manifest_data(), media_type="application/manifest+json")


# Runs that do not stand for the day: LinkedIn alone every 90 minutes (a 429 on one would turn
# the radar yellow and back all day).
STATUS_SKIPS = {"trickle"}
STATUS_LOOK_BACK = 30
SKIPPED_REASON = "IP check failed: the public IP was not in the required country (VPN off?)"
UNFINISHED_REASON = "it stopped without finishing (the computer slept or WSL stopped)"


def lock_holder_alive(lock: Path) -> bool:
    """Whether the run lock's process still runs (a run from the command line holds it too).
    Read like the observer reads it: the pid in the file and /proc, never the lock itself, so
    a run starting at that moment is not turned away."""
    try:
        pid = int(lock.read_text(encoding="utf-8").strip())
        argv = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace").split("\0")
    except (OSError, ValueError):
        return False
    # `.venv/bin/jobradar run ...` or `python -m jobradar run ...`: an argument named jobradar,
    # not merely a path through the jobradar folder (the panel's own Python has one).
    return any(Path(arg).name == "jobradar" for arg in argv)


def status_data(ctx: PanelContext, *, run_alive=None) -> dict:
    """For the JobRadar program's radar by the clock: whether a run is in progress, and the last
    daily, manual or catch-up run with the reason when it was not ok."""
    running = bool(ctx.runner.snapshot()["active"])
    if not running:
        running = run_alive() if run_alive is not None else lock_holder_alive(ctx.config.lock_path)
    run = next((row for row in ctx.store.recent_runs(STATUS_LOOK_BACK) if row.get("trigger") not in STATUS_SKIPS), None)
    last = None
    if run:
        state = run["status"]
        reason = run_reason(run)
        if state == "running" and not running:
            state, reason = "unfinished", UNFINISHED_REASON
        elif state == "skipped" and not reason:
            reason = SKIPPED_REASON
        last = {
            "status": state,
            "started_at": run["started_at"],
            "finished_at": run.get("finished_at"),
            "trigger": run.get("trigger"),
            "when": local_time(run["started_at"], ctx.config),
            "reason": reason,
        }
    return {"app": "jobradar", "version": __version__, "running": running, "last_run": last}


async def status():
    # async: it runs on the event loop's thread, like the pages, which share the store's
    # database connections.
    if _ctx is None:
        return JSONResponse({"error": "starting"}, status_code=503)
    return status_data(_ctx)


app.add_api_route("/healthz", healthz, methods=["GET"])
app.add_api_route("/manifest.webmanifest", manifest, methods=["GET"])
app.add_api_route("/api/status", status, methods=["GET"])


def _secret(data_dir) -> str:
    path = data_dir / "panel.secret"
    if not path.exists():
        path.write_text(secrets.token_hex(32), encoding="utf-8")
        path.chmod(0o600)
    return path.read_text(encoding="utf-8").strip()


def _install_pages(ctx: PanelContext) -> None:
    @ui.page("/")
    def _inbox(job: str | None = None):
        # /?job=<id> (the observer's "Panel" buttons) opens that job's drawer.
        inbox.render(ctx, open_job=job)

    @ui.page("/pipeline")
    def _pipeline():
        pipeline.render(ctx)

    @ui.page("/hub")
    def _hub():
        hub.render(ctx)

    @ui.page("/dashboard")
    def _dashboard():
        dashboard.render(ctx)

    @ui.page("/sources")
    def _sources():
        sources.render(ctx)

    @ui.page("/settings")
    def _settings():
        settings.render(ctx)


def main() -> None:
    global _ctx
    load_dotenv()
    config = load_config()
    if config.panel.host not in {"127.0.0.1", "localhost", "::1"}:
        raise SystemExit("panel.host must stay on the loopback interface")
    profile = load_profile()
    migrate(config.data_dir)
    _ctx = PanelContext(config, profile)
    app.add_static_files("/jobradar-theme", THEME)
    ui.add_head_html('<meta name="color-scheme" content="dark"><meta name="theme-color" content="#0c0e1a">', shared=True)
    ui.add_head_html('<link rel="manifest" href="/manifest.webmanifest">', shared=True)
    ui.add_head_html(BODY_FOCUS, shared=True)
    _install_pages(_ctx)

    def watch():
        # At start and then every few minutes, not only at start: a daily run killed by a
        # Windows update restart is caught up while the panel keeps running.
        while True:
            try:
                started = _ctx.runner.auto_start() if _ctx else None
                if started:
                    log_event("auto_start", trigger=started)
            except Exception as exc:
                log_event("auto_start_failed", error=type(exc).__name__)
            time.sleep(WATCH_SECONDS)

    threading.Thread(target=watch, daemon=True).start()
    ui.run(
        host=config.panel.host,
        port=config.panel.port,
        show=False,
        reload=False,
        title="JobRadar",
        dark=True,
        storage_secret=_secret(config.data_dir),
        favicon=FAVICON,
    )


if __name__ == "__main__":
    main()
