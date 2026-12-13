"""Inbox of canonical jobs and the detail drawer."""

from __future__ import annotations

from nicegui import ui

from datetime import date
import json
from urllib.parse import quote

from jobradar.config import COUNTRY_NAMES, quick_copy_items
from jobradar_panel.hub_github import load_cached_repos, match_repos_for_job
from jobradar_panel.layout import flags, frame, host_label, open_external, reduced, score_ring, short_date
from jobradar_panel.store import PIPELINE, SOURCE_COUNTRIES, SOURCE_NAMES, filter_jobs, find_job, is_new

# Filters behind the "Filters" button; their non-default values are counted on its badge.
_EXTRA = ("country", "language", "stage", "city", "polish", "contract", "source", "within_days", "status")
# Rows drawn at most (the count shows all matches).
MAX_ROWS = 300


def render(ctx, open_job: str | None = None) -> None:
    content = frame(ctx, "Inbox")
    state = {
        "region": "europe",
        "country": "",
        "language": "",
        "stage": "",
        "min_score": ctx.config.panel.default_min_score,
        "city": "",
        "polish": "",
        "contract": "",
        "source": "",
        "within_days": 0,
        "status": "",
        "text": "",
        "rows": [],
        "index": 0,
        "open": False,
    }
    drawer = ui.right_drawer(value=False, fixed=True).props("overlay width=480 no-swipe-open")
    ui_parts = {}

    def update(key, value):
        state[key] = value
        _badge(state, ui_parts)
        _fill(state, ui_parts, ctx, drawer)

    def toggle_filters():
        state["open"] = not state["open"]
        if state["open"]:
            ui_parts["panel"].classes(add="open")
        else:
            ui_parts["panel"].classes(remove="open")

    with content:
        with ui.element("section").classes("toolbar"):
            with ui.element("div").classes("toolbar-row"):
                ui.toggle(
                    {"europe": "Europe", "iran": "Iran", "all": "All"},
                    value="europe",
                    on_change=lambda e: update("region", e.value or "all"),
                ).classes("region-toggle").props("no-caps dense unelevated toggle-color=primary toggle-text-color=dark")
                ui.input(placeholder="Search title or company", on_change=lambda e: update("text", e.value or "")).classes("search").props("dense outlined clearable debounce=250").props('aria-label="Search title or company"')
                ui.number(value=state["min_score"], label="Min score", min=0, max=100, step=5, on_change=lambda e: update("min_score", int(e.value or 0))).classes("w-28").props("dense outlined")
                with ui.button(color=None, on_click=toggle_filters).classes("btn-ghost").props("unelevated no-caps icon=tune"):
                    ui.label("Filters")
                    ui_parts["badge"] = ui.label("0").classes("badge zero")
            with ui.element("div").classes("filter-panel") as panel:
                ui_parts["panel"] = panel
                with ui.element("div").classes("filter-inner"):
                    with ui.element("div").classes("filter-grid"):
                        country_options = {"": "Any country", **{code: f"{name} ({code})" for code, name in COUNTRY_NAMES.items()}}
                        ui.select(country_options, value="", label="Country", on_change=lambda e: update("country", e.value or "")).classes("w-40").props("dense outlined")
                        ui.select({"": "Any language", "en_ok": "English only", "en_post": "English posting"}, value="", label="Language", on_change=lambda e: update("language", e.value or "")).classes("w-40").props("dense outlined")
                        ui.select({"": "Any stage", "A": "A", "B": "B", "C": "C", "D": "D", "none": "none"}, value="", label="Stage", on_change=lambda e: update("stage", e.value or "")).classes("w-36").props("dense outlined")
                        ui.input(label="City", on_change=lambda e: update("city", e.value or "")).classes("w-32").props("dense outlined debounce=250")
                        ui.select({"": "Any", "required": "required", "nice_to_have": "nice to have", "not_required": "not required", "implied_by_language": "implied", "unknown": "unknown"}, value="", label="Polish", on_change=lambda e: update("polish", e.value or "")).classes("w-36").props("dense outlined")
                        ui.select({"": "Any", "uop": "UoP", "b2b": "B2B", "civil": "civil", "mixed": "mixed", "unknown": "unknown"}, value="", label="Contract", on_change=lambda e: update("contract", e.value or "")).classes("w-32").props("dense outlined")
                        source_options = {
                            "": "Any",
                            **{key: f"{SOURCE_NAMES[key]} ({SOURCE_COUNTRIES.get(key, '')})" for key in SOURCE_NAMES},
                        }
                        ui.select(source_options, value="", label="Source", on_change=lambda e: update("source", e.value or "")).classes("w-52").props("dense outlined")
                        ui.number(value=0, label="Posted / found within days", min=0, on_change=lambda e: update("within_days", int(e.value or 0))).classes("w-40").props("dense outlined")
                        ui.select({"": "Any", "new": "new", "applied": "applied", "interview": "interview", "offer": "offer", "rejected": "rejected", "hidden": "dismissed"}, value="", label="Status", on_change=lambda e: update("status", e.value or "")).classes("w-36").props("dense outlined")
        with ui.element("div").classes("result-meta"):
            ui_parts["count"] = ui.label("").classes("count")
            ui_parts["count_label"] = ui.label("")
        ui_parts["sheet"] = ui.element("section").classes("sheet")

    def refresh():
        _fill(state, ui_parts, ctx, drawer)

    ctx.register_refresh(refresh)
    refresh()
    if open_job:
        _open_linked(state, open_job, ctx, drawer)

    def on_key(event):
        if not event.action.keydown:
            return
        rows = state["rows"]
        if event.key == "Escape":
            drawer.hide()
        elif event.key == "j" and rows:
            state["index"] = min(state["index"] + 1, len(rows) - 1)
            _show(state, rows[state["index"]], ctx, drawer)
        elif event.key == "k" and rows:
            state["index"] = max(state["index"] - 1, 0)
            _show(state, rows[state["index"]], ctx, drawer)
        elif event.key == "a" and drawer.value and state.get("shown"):
            # Only the job open in the drawer: since applied jobs leave the list (1.8.1), the row
            # under the index is another job once one was applied.
            _apply(ctx, state, state["shown"], drawer)
        elif event.key == "x" and drawer.value and state.get("shown"):
            _dismiss(ctx, state, state["shown"], drawer)
        elif event.key == "r":
            try:
                ctx.runner.start("panel")
            except Exception:
                ui.notify("A run is already in progress")

    # ignore keys typed into inputs, so searching for "java" does not mark a job applied
    ui.keyboard(on_key=on_key, ignore=["input", "select", "button", "textarea"])


def _badge(state, ui_parts) -> None:
    active = sum(1 for key in _EXTRA if state[key])
    badge = ui_parts["badge"]
    badge.set_text(str(active))
    if active:
        badge.classes(remove="zero")
    else:
        badge.classes(add="zero")


def _fill(state, ui_parts, ctx, drawer):
    rows = filter_jobs(
        ctx.store.canonical_jobs(),
        region=state["region"],
        country=state["country"],
        language=state["language"],
        stage=state["stage"],
        min_score=state["min_score"] or 0,
        city=state["city"],
        polish=state["polish"],
        contract=state["contract"],
        source=state["source"],
        within_days=state["within_days"] or 0,
        status=state["status"],
        text=state["text"],
        stale_days=ctx.config.panel.hide_unseen_after_days,
        # No age limit since 1.8.0: a role stays while it is open (jobradar.retention), and the
        # new ones carry a "New" flag.
        # Marked applied (or further): it leaves the list for Pipeline; the Status filter still
        # finds it, and Undo brings it back (asked for on 2026-10-12).
        hide_tracked=True,
    )
    state["rows"] = rows
    state["index"] = min(state["index"], max(len(rows) - 1, 0))
    ui_parts["count"].set_text(str(len(rows)))
    ui_parts["count_label"].set_text("job" if len(rows) == 1 else "jobs")
    sheet = ui_parts["sheet"]
    sheet.clear()
    with sheet:
        if not rows:
            ui.label("No jobs match these filters. Lower the minimum score or clear a filter.").classes("empty")
            return
        # Since 1.8.0 the database holds ~1,900 open roles: drawing them all (min score 0) made the
        # page slow. The list is sorted by score, so the first rows are the ones worth reading.
        for index, job in enumerate(rows[:MAX_ROWS]):
            row = ui.element("article").classes("job-row").props('tabindex="0"')
            row.on("click", lambda _e, job=job, index=index: _open(state, index, job, ctx, drawer))
            row.on("keydown.enter", lambda _e, job=job, index=index: _open(state, index, job, ctx, drawer))
            with row:
                score_ring(job.get("score"), ctx.config, order=index)
                with ui.element("div").classes("job-main"):
                    with ui.element("div").classes("job-title-line"):
                        ui.label(job.get("title") or "Untitled").classes("job-title").props('dir="auto"')
                        stage = job.get("stage") or "none"
                        ui.label(stage).classes(f"stage {stage}")
                    with ui.element("div").classes("job-meta"):
                        ui.label(job.get("company") or "Unknown company").classes("company").props('dir="auto"')
                        place = ", ".join(part for part in (job.get("city"), job.get("country")) if part) or "Unknown location"
                        ui.label(place).props('dir="auto"')
                        when = short_date(job.get("posted_at") or job.get("first_seen_at"))
                        if when:
                            ui.label(when)
                with ui.element("div").classes("job-tags"):
                    if job.get("status") in PIPELINE:
                        ui.label(job["status"].title()).classes("flag green")
                    elif is_new(job, ctx.config.panel.new_days):
                        ui.label("New").classes("flag fresh")
                    for label, css in flags(job):
                        ui.label(label).classes(css)
                    # One chip per source; a job posted in several cities has one copy per city.
                    for name in dict.fromkeys(item["source"] for item in job.get("sources") or []):
                        ui.label(name).classes("chip source")
                with ui.element("div").classes("job-row-actions"):
                    if job.get("status") == "hidden":
                        ui.button(color=None).classes("btn-ghost btn-small btn-icon").props(
                            'unelevated round dense icon=undo title="Restore to inbox" aria-label="Restore job"'
                        ).on("click.stop", lambda _e, job=job: _undo(ctx, state, job, drawer, from_row=True))
                    elif job.get("status") not in PIPELINE:
                        ui.button(color=None).classes("btn-ghost btn-small btn-icon dismiss-btn").props(
                            'unelevated round dense icon=close title="Dismiss (hide now and remove from database on next run)" aria-label="Dismiss job"'
                        ).on("click.stop", lambda _e, job=job: _dismiss(ctx, state, job, drawer, from_row=True))
        if len(rows) > MAX_ROWS:
            ui.label(f"Showing the top {MAX_ROWS} of {len(rows)}. Raise the minimum score or use a filter to see the rest.").classes("empty")


def _open(state, index, job, ctx, drawer):
    state["index"] = index
    _show(state, job, ctx, drawer)


def _open_linked(state, job_id, ctx, drawer):
    """A link from the observer: that job's drawer, also when it is applied or the filters hide it."""
    job = find_job(ctx.store.canonical_jobs(), job_id)
    if job is None:
        ui.notify("That job is no longer in JobRadar (it closed or was cleaned up)")
        return
    ids = [row["id"] for row in state["rows"]]
    if job["id"] in ids:
        state["index"] = ids.index(job["id"])
    _show(state, job, ctx, drawer)


def observer_kit_url(observer_url: str, job_id: str, title: str = "") -> str:
    """Deep-link into Observer's Apply kit dialog for one role, or '' when Observer is disabled."""
    base = (observer_url or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")) or not job_id:
        return ""
    query = f"kit={quote(job_id, safe='')}"
    if title:
        query += f"&title={quote(title, safe='')}"
    return f"{base}/?{query}"


def _copy_text(label: str, text: str) -> None:
    payload = json.dumps(text)
    ui.run_javascript(
        f"navigator.clipboard.writeText({payload}).catch(() => {{ "
        f"const el = document.createElement('textarea'); el.value = {payload}; "
        f"document.body.appendChild(el); el.select(); document.execCommand('copy'); el.remove(); }})"
    )
    ui.notify(f"Copied {label}")


def _show(state, job, ctx, drawer):
    state["shown"] = job
    drawer.clear()
    drawer.show()
    rules = job.get("rules") or {}
    llm = job.get("llm") or {}
    with drawer:
        with ui.element("div").classes("detail-wrap reduce" if reduced(ctx) else "detail-wrap"):
            with ui.element("div").classes("detail-head"):
                score_ring(job.get("score"), ctx.config, size="score-ring-lg")
                with ui.element("div"):
                    ui.label(job.get("title") or "Untitled").classes("detail-title")
                    sub = ", ".join(part for part in (job.get("company"), job.get("city"), job.get("country")) if part)
                    ui.label(sub).classes("detail-sub")
                ui.button(color=None, on_click=drawer.hide).classes("btn-ghost").props('unelevated round dense icon=close aria-label="Close"')
            with ui.element("div").classes("actions"):
                if job.get("status") in PIPELINE:
                    # Already recorded: show it, with a way back for a mis-click.
                    when = short_date(job.get("applied_at"))
                    ui.label(f"Applied {when}".strip()).classes("flag green applied-mark")
                    ui.button(color=None, text="Undo", on_click=lambda: _undo(ctx, state, job, drawer)).classes("btn-ghost").props("unelevated no-caps icon=undo")
                elif job.get("status") == "hidden":
                    ui.label("Dismissed").classes("flag rose applied-mark")
                    ui.button(color=None, text="Undo", on_click=lambda: _undo(ctx, state, job, drawer)).classes("btn-ghost").props("unelevated no-caps icon=undo")
                else:
                    ui.button(color=None, text="Mark applied", on_click=lambda: _apply(ctx, state, job, drawer)).classes("btn-primary").props("unelevated no-caps icon=send")
                    ui.button(color=None, text="Dismiss", on_click=lambda: _dismiss(ctx, state, job, drawer)).classes("btn-ghost btn-danger").props(
                        'unelevated no-caps icon=delete_outline title="Dismiss (x) — hides now and removes from database on next run"'
                    )
                seen = set()
                all_sources = job.get("sources") or []
                active_sources = [item for item in all_sources if not item.get("expired")]
                for item in (active_sources or all_sources):
                    host = host_label(item["url"])
                    if host in seen:
                        continue
                    seen.add(host)
                    ui.button(color=None, text=f"Open on {host}", on_click=lambda _e, url=item["url"]: open_external(url)).classes("btn-ghost").props("unelevated no-caps icon=open_in_new")
                kit_url = observer_kit_url(ctx.config.panel.observer_url, job["id"], job.get("title") or "")
                if kit_url:
                    ui.button(
                        color=None,
                        text="Apply kit",
                        on_click=lambda _e, url=kit_url: ui.navigate.to(url),
                    ).classes("btn-ghost").props(
                        'unelevated no-caps icon=description title="Open Apply kit in Observer (cover letter, CV tweaks, work permit note)"'
                    )
            parts = (job.get("breakdown") or {}).get("parts") or []
            if parts:
                with ui.element("div").classes("chip-list"):
                    for part in parts:
                        css = "part up" if part.get("value", 0) > 0 else "part down"
                        ui.label(part.get("label") or "").classes(css)
            with ui.element("div").classes("summary"):
                ui.label(llm.get("summary") or "Not checked by the LLM yet. The score comes from the rules only.")
                if llm.get("why_fit"):
                    ui.label(llm["why_fit"]).classes("muted q-mt-sm")
            matched = llm.get("matched_skills") or rules.get("matched_skills") or []
            missing = llm.get("missing_skills") or rules.get("missing_skills") or []
            if matched:
                ui.label("Matched skills").classes("section-title")
                with ui.element("div").classes("chip-list"):
                    for skill in matched:
                        ui.label(skill).classes("flag green")
            if missing:
                ui.label("Missing skills").classes("section-title")
                with ui.element("div").classes("chip-list"):
                    for skill in missing:
                        ui.label(skill).classes("chip")
            if llm.get("red_flags"):
                ui.label("Red flags").classes("section-title")
                with ui.element("div").classes("chip-list"):
                    for flag in llm["red_flags"]:
                        ui.label(flag).classes("flag rose")
            if llm.get("cv_version"):
                ui.label(f"Suggested CV: {llm['cv_version']}").classes("muted")
            copy_items = quick_copy_items(ctx.profile)
            if copy_items:
                ui.label("Quick copy").classes("section-title")
                with ui.element("div").classes("chip-list"):
                    for label, value in copy_items:
                        preview = value if len(value) <= 120 else value[:117] + "..."
                        ui.button(
                            color=None,
                            text=label,
                            on_click=lambda _e, lbl=label, val=value: _copy_text(lbl, val),
                        ).classes("btn-ghost btn-small").props("unelevated no-caps dense icon=content_copy").tooltip(preview)
            cached_repos = load_cached_repos(ctx.config.data_dir).get("repos") or []
            matched_repos = match_repos_for_job(job, cached_repos, limit=3)
            if matched_repos:
                ui.label("Suggested GitHub repos to mention").classes("section-title")
                with ui.element("div").classes("flex flex-col gap-2"):
                    for repo in matched_repos:
                        snippet = f"{repo['name']} — {repo['description']} ({repo['html_url']})" if repo.get("description") else repo["html_url"]
                        with ui.element("div").classes("summary"):
                            with ui.element("div").classes("flex items-center justify-between gap-2"):
                                ui.label(repo["name"]).classes("section-title")
                                with ui.element("div").classes("flex gap-1"):
                                    ui.button(
                                        color=None,
                                        text="Copy",
                                        on_click=lambda _e, lbl=repo["name"], val=snippet: _copy_text(lbl, val),
                                    ).classes("btn-ghost btn-small").props("unelevated no-caps dense icon=content_copy")
                                    ui.button(
                                        color=None,
                                        on_click=lambda _e, url=repo["html_url"]: open_external(url),
                                    ).classes("btn-ghost btn-small btn-icon").props('unelevated round dense icon=open_in_new title="Open on GitHub"')
                            if repo.get("description"):
                                ui.label(repo["description"]).classes("muted")
                            if repo.get("matched_terms"):
                                with ui.element("div").classes("chip-list q-mt-xs"):
                                    for term in repo["matched_terms"]:
                                        ui.label(term).classes("chip")
            with ui.expansion("Notes & follow-up", icon="edit_note", value=bool(job.get("notes") or job.get("next_action"))).classes("w-full"):
                with ui.element("div").classes("flex flex-col gap-2 q-pa-sm"):
                    with ui.element("div").classes("form-grid"):
                        act_in = ui.input(label="Next action", value=job.get("next_action") or "").props("dense outlined")
                        date_in = ui.input(label="Follow-up date", value=job.get("next_action_date") or "").props("dense outlined")
                    notes_in = ui.textarea(label="Recruiter / interview notes", value=job.get("notes") or "").classes("w-full").props("dense outlined autogrow")
                    ui.button(
                        color=None,
                        text="Save notes",
                        on_click=lambda _e, jid=job["id"], n=notes_in, a=act_in, d=date_in: _save_drawer_notes(ctx, state, job, n.value or "", a.value or "", d.value or ""),
                    ).classes("btn-ghost btn-small").props("unelevated no-caps icon=save")
            with ui.expansion("Full description").classes("w-full"):
                ui.markdown(job.get("description") or "_No description stored._")


def _apply(ctx, state, job, drawer) -> None:
    """One click records the application: today's date and the CV the LLM suggested
    (the separate Application form was removed on 2026-10-11)."""
    if job.get("status") in PIPELINE:
        return
    today = date.today().isoformat()
    ctx.store.set_status(job["id"], "applied", applied_at=today, cv_version=(job.get("llm") or {}).get("cv_version"))
    ui.notify("Marked as applied")
    ctx.refresh_lists()
    if drawer.value:
        _show(state, dict(job, status="applied", applied_at=today), ctx, drawer)


def _dismiss(ctx, state, job, drawer, *, from_row: bool = False) -> None:
    """Hide immediately from Inbox/Dashboard/Observer and mark for permanent purge on next run."""
    if job.get("status") in PIPELINE or job.get("status") == "hidden":
        return
    ctx.store.set_status(job["id"], "hidden", note="dismissed")
    ui.notify("Dismissed (will be removed from DB on next run)")
    ctx.refresh_lists()
    if from_row:
        if drawer.value and state.get("shown") and state["shown"]["id"] == job["id"]:
            drawer.hide()
    elif drawer.value:
        _show(state, dict(job, status="hidden"), ctx, drawer)


def _save_drawer_notes(ctx, state, job, notes: str, next_action: str, next_action_date: str) -> None:
    ctx.store.save_notes(job["id"], notes=notes, next_action=next_action, next_action_date=next_action_date)
    job["notes"] = notes.strip()
    job["next_action"] = next_action.strip()
    job["next_action_date"] = next_action_date.strip()
    ctx.refresh_lists()
    ui.notify("Saved notes")


def _undo(ctx, state, job, drawer, *, from_row: bool = False) -> None:
    was_hidden = job.get("status") == "hidden"
    ctx.store.set_status(job["id"], "new", note="undo dismiss" if was_hidden else "undo applied")
    ui.notify("Restored to inbox" if was_hidden else "No longer marked as applied")
    ctx.refresh_lists()
    if not from_row and drawer.value:
        _show(state, dict(job, status="new"), ctx, drawer)
