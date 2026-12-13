"""Shared chrome for the desktop panel."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
from pathlib import Path

from nicegui import ui

from jobradar.config import AppConfig, Profile
from jobradar.pipeline.llm import provider_key_status
from jobradar.pipeline.run import SOURCE_ORDER
from jobradar_panel.runner import PanelRunner, RunInProgress
from jobradar_panel.store import PIPELINE, SOURCE_NAMES, Store, run_reason

THEME = Path(__file__).resolve().parent / "theme" / "jobradar.css"
NAV = (
    ("Inbox", "/"),
    ("Pipeline", "/pipeline"),
    ("Hub", "/hub"),
    ("Dashboard", "/dashboard"),
    ("Sources", "/sources"),
    ("Settings", "/settings"),
)

# Exact same Lush Aurora Midnight Neon SVG mark used in JobRadar Observer.
_RADAR_MARK_SVG = """<svg viewBox="0 0 32 32" aria-hidden="true">
  <defs>
    <radialGradient id="jr-aurora-disc" cx="30%" cy="25%" r="80%">
      <stop offset="0%" stop-color="#6366f1" stop-opacity="0.45"/>
      <stop offset="60%" stop-color="#262d5a" stop-opacity="0.88"/>
      <stop offset="100%" stop-color="#161b3a" stop-opacity="0.96"/>
    </radialGradient>
    <linearGradient id="jr-aurora-beam" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#8a8fff"/>
      <stop offset="100%" stop-color="#e879f9"/>
    </linearGradient>
  </defs>
  <circle cx="16" cy="16" r="13.5" fill="url(#jr-aurora-disc)" stroke="url(#jr-aurora-beam)" stroke-width="1.6"/>
  <circle cx="16" cy="16" r="7.5" fill="none" stroke="rgba(226,234,255,0.28)" stroke-width="1.2"/>
  <g class="radar-sweep">
    <path d="M16 16 L19.1 3.6 A12.8 12.8 0 0 1 26.8 9.2 Z" fill="url(#jr-aurora-beam)" fill-opacity="0.34"/>
    <line x1="16" y1="16" x2="26.5" y2="9.2" stroke="#e879f9" stroke-width="1.8" stroke-linecap="round"/>
  </g>
  <circle class="radar-blip" cx="21.8" cy="12.4" r="2.4" fill="#7cf0c8"/>
</svg>"""


class PanelContext:
    def __init__(self, config: AppConfig, profile: Profile):
        self.config = config
        self.profile = profile
        self.store = Store(config.data_dir / "jobradar.db", config.data_dir / "tracker.db")
        self.runner = PanelRunner(config)
        self.settings = load_settings(config)
        self._refreshers: list = []

    def register_refresh(self, callback) -> None:
        """Refresh this page's list after a save or a finished run. Every page load registers
        one, so it is dropped again when the browser tab's client is deleted; before that the
        list grew for as long as the panel ran and every save rebuilt pages nobody had open."""
        self._refreshers.append(callback)
        try:
            client = ui.context.client
        except (RuntimeError, AttributeError):
            return  # outside a page (tests)
        client.on_delete(lambda: self._drop_refresh(callback))

    def _drop_refresh(self, callback) -> None:
        try:
            self._refreshers.remove(callback)
        except ValueError:
            pass

    def refresh_lists(self) -> None:
        for callback in list(self._refreshers):
            try:
                callback()
            except Exception:
                continue


def settings_path(config: AppConfig) -> Path:
    return config.data_dir / "ui_settings.json"


def load_settings(config: AppConfig) -> dict:
    path = settings_path(config)
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"reduce_effects": config.panel.reduce_effects}


def save_settings(ctx: PanelContext) -> None:
    path = settings_path(ctx.config)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ctx.settings), encoding="utf-8")


def score_class(score: int, config: AppConfig) -> str:
    if score >= config.panel.score_colors.high:
        return "score high"
    if score >= config.panel.score_colors.mid:
        return "score mid"
    return "score"


_RING_R = 21.75  # in a 48x48 viewBox with a 3.5 stroke
_RING_C = 2 * math.pi * _RING_R


def score_ring(score, config: AppConfig, *, size: str = "", order: int = 0):
    """Score as an SVG ring (sharp at any zoom) that draws itself on render.

    order staggers the first rows; only the first 14 animate (what is on screen)."""
    value = max(0, min(int(score or 0), 100))
    tier = score_class(value, config).replace("score", "").strip() or "low"
    fill = "fill" if order < 14 else ""
    dash = f"{value / 100 * _RING_C:.2f} {_RING_C + 4:.2f}"
    arc = f'<circle class="arc" cx="24" cy="24" r="{_RING_R}" stroke-dasharray="{dash}"/>' if value else ""
    svg = f'<svg viewBox="0 0 48 48" aria-hidden="true"><circle class="track" cx="24" cy="24" r="{_RING_R}"/>{arc}</svg>'
    with ui.element("div").classes(" ".join(part for part in ("score-ring", tier, size, fill) if part)).style(f"--d: {order * 40}ms").props(f'role="img" aria-label="Score {value}"') as ring:
        ui.html(svg).classes("score-ring-svg")  # built here from numbers only; the default sanitizer keeps svg/circle
        ui.label(str(value)).classes("score-ring-value")
    return ring


def short_date(stamp: str | None) -> str:
    """'2026-10-04...' -> '4 Oct' (with the year only when it is not this year)."""
    from datetime import datetime

    if not stamp:
        return ""
    try:
        day = datetime.fromisoformat(stamp[:10]).date()
    except ValueError:
        return stamp[:10]
    today = datetime.now().date()
    text = f"{day.day} {day.strftime('%b')}"
    return text if day.year == today.year else f"{text} {day.year}"


def local_time(stamp: str | None, config: AppConfig) -> str:
    """UTC ISO stamp -> 'today 13:02' / '4 Oct 13:02' in this computer's time zone.

    Not run.timezone (Europe/Warsaw, used for the daily LLM counter and backup folders): the
    user reads the panel in Tehran, where a 09:30 run showed as 08:00."""
    from datetime import datetime

    if not stamp:
        return ""
    try:
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return stamp
    local = moment.astimezone()  # system local time zone
    today = datetime.now(local.tzinfo).date()
    if local.date() == today:
        return f"today {local:%H:%M}"
    return f"{short_date(local.isoformat())} {local:%H:%M}"


def host_label(url: str) -> str:
    from urllib.parse import urlparse

    host = urlparse(url or "").netloc.lower()
    return host[4:] if host.startswith("www.") else host or "posting"


def flags(job: dict) -> list[tuple[str, str]]:
    from jobradar.pipeline.scoring import merged_fields

    # The same view the score uses: LLM fields where present, rules otherwise.
    rules = merged_fields(job.get("rules") or {}, job.get("llm") or None)
    found = []
    if job.get("analysis_status") in ("rules_only", "llm_failed"):
        found.append(("Not checked by LLM", "flag pending"))
    if rules.get("no_sponsorship"):
        found.append(("No visa sponsorship", "flag rose"))
    if rules.get("polish") == "required":
        found.append(("Polish required", "flag rose"))
    req_langs = list(rules.get("other_languages_title") or []) + list(rules.get("other_languages_text") or [])
    if req_langs:
        unique = list(dict.fromkeys(lang.title() for lang in req_langs))
        found.append((f"{', '.join(unique)} required", "flag rose"))
    elif rules.get("implied_local_language"):
        found.append((f"{str(rules['implied_local_language']).title()} post", "flag amber"))
    if rules.get("contract") == "b2b":
        found.append(("B2B only", "flag amber"))
    if rules.get("foreigners_signal"):
        found.append(("Foreigners welcome", "flag green"))
    years = rules.get("years_required")
    # From 4: 3 years cost nothing since the years target became 3 (2026-10-12).
    if isinstance(years, int) and years >= 4:
        found.append((f"{years}+ yrs", "flag amber"))
    if rules.get("degree_required") == "required":
        found.append(("Degree required", "flag"))
    return found


def _wsl_interop_env() -> dict[str, str]:
    """Return an env pointing at WSL2's permanent root interop socket so background panels
    never hang on a dead ephemeral shell's /run/WSL/<ppid>_interop socket."""
    env = dict(os.environ)
    for sock in ("/run/WSL/1_interop", "/run/WSL/2_interop"):
        if os.path.exists(sock):
            env["WSL_INTEROP"] = sock
            return env
    env.pop("WSL_INTEROP", None)
    return env


def open_external(url: str) -> None:
    """Open a job link in the Windows default browser.

    Links come from job boards, so only http(s) is opened, and not through cmd.exe: cmd treats
    & | ^ < > in an unquoted argument as its own syntax (a query string with & would be cut, or
    run as a command). Not through explorer.exe either: it reads a URL with ? as a path and opens
    File Explorer (every Indeed link, /viewjob?jk=...). rundll32 url.dll,FileProtocolHandler hands
    the rest of its command line raw to the default browser, so spaces and quotes are encoded."""
    from urllib.parse import quote, urlparse

    if urlparse(url or "").scheme not in ("http", "https"):
        ui.notify("Not a web link")
        return
    command = shutil.which("rundll32.exe")
    if command:
        safe_url = quote(url, safe="!#$%&'()*+,/:;=?@[]~")
        # Pin to WSL2's live root interop socket (/run/WSL/1_interop) and use a Windows cwd
        # because url.dll,FileProtocolHandler fails silently on \\wsl.localhost UNC paths.
        env = _wsl_interop_env()
        cwd = "/mnt/c" if os.path.isdir("/mnt/c") else None
        subprocess.Popen([command, "url.dll,FileProtocolHandler", safe_url], env=env, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    ui.navigate.to(url, new_tab=True)


def reduced(ctx: PanelContext) -> bool:
    return bool(ctx.settings.get("reduce_effects"))


def frame(ctx: PanelContext, active: str):
    ui.add_css(THEME.read_text(encoding="utf-8"))
    ui.dark_mode(True)
    ui.colors(primary="#8a8fff", secondary="#c084fc", positive="#7cf0c8", negative="#ff8a9e", warning="#fbbf24")
    root = ui.element("div").classes("app-bg reduce" if reduced(ctx) else "app-bg")
    with root:
        with ui.element("div").classes("sky"):
            ui.element("div").classes("rings")
            ui.element("div").classes("sweep")
        with ui.element("div").classes("shell"):
            with ui.element("header").classes("topbar"):
                with ui.element("div").classes("brand"):
                    ui.html(_RADAR_MARK_SVG, sanitize=False).classes("radar-mark")
                    ui.label("JobRadar")
                with ui.element("nav").classes("nav"):
                    for label, path in NAV:
                        link = ui.link(label, path).classes("nav-link active" if label == active else "nav-link")
                        if label == active:
                            link.props('aria-current="page"')
                    # The other system, in the same tab (asked for on 2026-10-18); Back returns.
                    observer = ctx.config.panel.observer_url
                    if observer.startswith(("http://", "https://")):
                        ui.link("Observer ↗", observer).classes("nav-link nav-other").props('title="JobRadar Observer: map, costs, Ask"')
                with ui.element("div").classes("run-area"):
                    with ui.element("div").classes("run-status"):
                        dot = ui.element("span").classes("dot")
                        with ui.element("div").classes("run-text"):
                            status = ui.label("")
                            reason = ui.label("").classes("run-reason")
                    strip = ui.label("").classes("progress-strip")
                    stop = ui.button(color=None, text="Stop", on_click=ctx.runner.stop).classes("btn-ghost").props("unelevated no-caps")
                    ui.button(color=None, text="Run now", on_click=lambda: _run(ctx, strip)).classes("btn-primary").props("unelevated no-caps")
            content = ui.element("main").classes("content")
    parts = {"dot": dot, "status": status, "reason": reason, "strip": strip, "stop": stop}
    _show_last_run(ctx, parts)
    ui.timer(ctx.config.panel.progress_poll_seconds, lambda: _poll(ctx, parts))
    return content


def _show_last_run(ctx: PanelContext, parts: dict) -> None:
    runs = ctx.store.recent_runs(1)
    parts["stop"].set_visibility(False)
    if not runs:
        parts["status"].set_text("No runs yet")
        parts["dot"].classes(replace="dot")
        return
    run = runs[0]
    state = run["status"] if run["status"] in ("ok", "partial", "failed") else ""
    parts["dot"].classes(replace=f"dot {state}".strip())
    parts["status"].set_text(f"Last run {local_time(run['started_at'], ctx.config)}, {run['status']}")
    _show_reason(parts["reason"], run_reason(run))


def _show_reason(label, text: str) -> None:
    """Why the last run is partial or failed, next to its status; the full text on hover."""
    label.set_text(text)
    if text:
        label.props(f'title="{text}"')
    else:
        label.props(remove="title")


def _run(ctx: PanelContext, strip) -> None:
    try:
        ctx.runner.start("panel")
        strip.set_text("Run started")
        strip.classes(add="on")
    except RunInProgress:
        ui.notify("A run is already in progress")


RUN_SOURCES = SOURCE_ORDER


def progress_text(snap: dict, enabled: dict[str, bool], config: AppConfig) -> str:
    """One line for the run in progress: each source done with its new jobs, the one running now
    (or waiting after a LinkedIn 429), the ones after it, then scoring. Only the sources this run
    set out to collect and that are turned on: pracuj.pl reaches JobRadar through Hexjobs, and a
    LinkedIn retry collects LinkedIn alone."""
    planned = [name for name in (snap.get("planned") or RUN_SOURCES) if enabled.get(name, True)]
    done = snap.get("sources") or {}
    parts = []
    for name in planned:
        info = done.get(name)
        if info is not None:
            status = info.get("status", "ok")
            parts.append(f"{SOURCE_NAMES.get(name, name)}: {info.get('new', 0)} new" + ("" if status == "ok" else f" ({status})"))
    left = [name for name in planned if name not in done]
    if not left:
        return "; ".join(parts + ["scoring and LLM"])
    current = SOURCE_NAMES.get(left[0], left[0])
    last = (snap.get("events") or [{}])[-1]
    if last.get("event") == "source_waiting" and last.get("source") == left[0]:
        minutes = round(float(last.get("seconds", 0)) / 60)
        parts.append(f"{current}: waiting {minutes} min after a 429 (since {local_time(last.get('ts'), config).split(' ')[-1]})")
    else:
        parts.append(f"{current}: collecting")
    if left[1:]:
        parts.append("then " + ", ".join(SOURCE_NAMES.get(name, name) for name in left[1:]))
    return "; ".join(parts)


def _poll(ctx: PanelContext, parts: dict) -> None:
    # Runs every few seconds: only touch the page when something changed, so an idle
    # panel sends nothing to the browser.
    strip = parts["strip"]
    snap = ctx.runner.snapshot()
    if snap["active"]:
        enabled = {name: getattr(ctx.config.sources, name).enabled for name in RUN_SOURCES}
        text = progress_text(snap, enabled, ctx.config)
        if text != strip.text:
            strip.set_text(text)
            strip.props(f'title="{text}"')
        if parts.get("state") != "running":
            parts["state"] = "running"
            strip.classes(add="on")
            parts["dot"].classes(replace="dot running")
            parts["status"].set_text("Running")
            _show_reason(parts["reason"], "")
            parts["stop"].set_visibility(True)
        return
    if snap["finished"] and not snap["announced"]:
        summary = snap["summary"]
        ui.notify(f"Run finished: {summary.get('new', 0)} new jobs, {summary.get('scored_ge_70', 0)} scored 70 or more")
        ctx.runner.announced = True
        strip.set_text("")
        strip.classes(remove="on")
        parts["state"] = "idle"
        _show_last_run(ctx, parts)
        ctx.refresh_lists()
        return
    if parts.get("state") == "running":
        parts["state"] = "idle"
        strip.set_text("")
        strip.classes(remove="on")
        _show_last_run(ctx, parts)


def provider_status(ctx: PanelContext) -> list[dict]:
    return provider_key_status(ctx.config.llm)


def move_status(current: str, step: int) -> str | None:
    if current not in PIPELINE:
        return PIPELINE[0] if step > 0 else None
    index = PIPELINE.index(current) + step
    if index < 0 or index >= len(PIPELINE):
        return None
    return PIPELINE[index]
