"""Application pipeline lanes.

Each lane scrolls on its own, so the board fits the window. A lane of more than ``GROUP_FROM``
applications is grouped by the week they were sent, newest open, older ones folded: on
2026-11-02 there were 369 in Applied, one column of tall cards about 68,000 px long. A search
over title and company sits above the board."""

from datetime import date, timedelta

from nicegui import ui

from jobradar_panel.layout import frame, move_status, score_ring, short_date
from jobradar_panel.store import PIPELINE

GROUP_FROM = 10


def week_groups(jobs: list[dict], today: date) -> list[tuple[str, list[dict]]]:
    """(label, jobs) by the Monday of the week each was applied, newest week first; in a week the
    newest application first, then the best score. Jobs with no date come last."""
    this_monday = today - timedelta(days=today.weekday())
    weeks: dict[date | None, list[dict]] = {}
    for job in jobs:
        weeks.setdefault(_monday(job.get("applied_at")), []).append(job)

    def label(monday: date | None) -> str:
        if monday is None:
            return "No date"
        if monday == this_monday:
            return "This week"
        if monday == this_monday - timedelta(days=7):
            return "Last week"
        text = f"Week of {monday.day} {monday:%b}"
        return text if monday.year == today.year else f"{text} {monday.year}"

    order = sorted(weeks, key=lambda monday: (monday is None, -(monday.toordinal() if monday else 0)))
    return [(label(monday), _newest_first(weeks[monday])) for monday in order]


def matches(job: dict, text: str) -> bool:
    query = (text or "").casefold().strip()
    if not query:
        return True
    return query in f"{job.get('title') or ''} {job.get('company') or ''}".casefold()


def _monday(stamp: str | None) -> date | None:
    try:
        day = date.fromisoformat((stamp or "")[:10])
    except ValueError:
        return None
    return day - timedelta(days=day.weekday())


def _newest_first(jobs: list[dict]) -> list[dict]:
    return sorted(jobs, key=lambda job: ((job.get("applied_at") or "")[:10], job.get("score") or 0), reverse=True)


def render(ctx) -> None:
    content = frame(ctx, "Pipeline")
    # Which week groups the person opened or folded, kept across a refresh (a move rebuilds).
    state = {"text": "", "open": {}}
    with content:
        with ui.element("div").classes("toolbar"), ui.element("div").classes("toolbar-row"):
            ui.input(placeholder="Search title or company", on_change=lambda e: _search(e.value)).classes("search").props(
                "dense outlined clearable debounce=250"
            ).props('aria-label="Search title or company"')
            summary = ui.label("").classes("muted")
        board = ui.element("section").classes("lanes")

    def _search(value) -> None:
        state["text"] = value or ""
        refresh()

    def _toggled(key: str, event) -> None:
        state["open"][key] = (event.args or {}).get("newState") == "open"

    def refresh():
        everything = [job for job in ctx.store.canonical_jobs() if job.get("status") in PIPELINE]
        jobs = [job for job in everything if matches(job, state["text"])]
        summary.set_text(f"{len(jobs)} of {len(everything)}" if state["text"].strip() else f"{len(everything)} in the pipeline")
        today = date.today()
        order = 0
        board.clear()
        with board:
            for status in PIPELINE:
                column_jobs = [job for job in jobs if job.get("status") == status]
                with ui.element("div").classes(f"lane lane-{status}"):
                    with ui.element("div").classes("lane-head"):
                        ui.label(status.title()).classes("title")
                        ui.label(str(len(column_jobs))).classes("lane-count")
                    if not column_jobs:
                        ui.label("No match" if state["text"].strip() else "Nothing here yet").classes("empty")
                    elif len(column_jobs) <= GROUP_FROM:
                        for job in _newest_first(column_jobs):
                            _row(ctx, job, refresh, order)
                            order += 1
                    else:
                        for index, (label, group) in enumerate(week_groups(column_jobs, today)):
                            key = f"{status}:{label}"
                            opened = bool(state["text"].strip()) or state["open"].get(key, index == 0)
                            week = ui.element("details").classes("week").props("open" if opened else "")
                            week.on("toggle", lambda event, key=key: _toggled(key, event), ["newState"])
                            with week:
                                with ui.element("summary"):
                                    ui.label(label)
                                    ui.label(str(len(group))).classes("week-count")
                                with ui.element("div").classes("week-rows"):
                                    for job in group:
                                        _row(ctx, job, refresh, order)
                                        order += 1

    ctx.register_refresh(refresh)
    refresh()


def _row(ctx, job, refresh, order) -> None:
    """One application on one line: score, title (opens the role), company and date, moves."""
    with ui.element("article").classes("pipe-row"):
        score_ring(job.get("score"), ctx.config, size="score-ring-xs", order=order)
        with ui.element("div").classes("pipe-row-main"):
            ui.link(job.get("title") or "Untitled", f"/?job={job['id']}").classes("job-title").props('title="Open this role"')
            when = short_date(job.get("applied_at"))
            ui.label(" · ".join(part for part in (job.get("company") or "", f"applied {when}" if when else "") if part)).classes(
                "muted pipe-row-sub"
            )
        with ui.element("div").classes("move"):
            previous = move_status(job["status"], -1)
            nxt = move_status(job["status"], 1)
            if previous:
                ui.button(color=None, on_click=lambda _e, job=job, previous=previous: _move(ctx, job, previous, refresh)).classes(
                    "btn-ghost btn-small btn-icon"
                ).props(f'unelevated no-caps icon=chevron_left title="Back to {previous.title()}" aria-label="Back to {previous.title()}"')
            if nxt:
                ui.button(color=None, text=nxt.title(), on_click=lambda _e, job=job, nxt=nxt: _move(ctx, job, nxt, refresh)).classes(
                    "btn-ghost btn-small"
                ).props("unelevated no-caps icon-right=chevron_right")


def _move(ctx, job, status, refresh) -> None:
    ctx.store.set_status(job["id"], status)
    ui.notify(f"Moved to {status}")
    refresh()
