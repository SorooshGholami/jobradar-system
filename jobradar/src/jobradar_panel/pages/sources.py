"""Recent collection runs and per-source results."""

from collections import defaultdict

from nicegui import ui

from jobradar_panel.layout import frame, local_time
from jobradar_panel.store import SOURCE_COUNTRIES, SOURCE_NAMES, run_reason


def render(ctx) -> None:
    content = frame(ctx, "Sources")
    with content:
        with ui.element("div").classes("result-meta"):
            ui.label("Last 7 runs").classes("title")
        body = ui.element("section").classes("sheet")

    def refresh():
        body.clear()
        runs = ctx.store.recent_runs(7)
        with body:
            if not runs:
                ui.label("No runs yet. Press Run now to collect jobs.").classes("empty")
                return
            for run in runs:
                state = run["status"] if run["status"] in ("ok", "partial", "failed") else ""
                with ui.element("article").classes("run-row"):
                    ui.element("span").classes(f"dot {state}".strip())
                    with ui.element("div"):
                        ui.label(local_time(run["started_at"], ctx.config)).classes("run-when")
                        ui.label(f"{run['status']}, started by {run['trigger']}").classes("muted")
                        reason = run_reason(run)
                        if reason:
                            ui.label(reason).classes("run-why")
                    with ui.element("div").classes("run-sources"):
                        for name, parts in _by_source(run["sources"]).items():
                            with ui.element("div"):
                                fetched = sum(part["fetched"] or 0 for part in parts)
                                new = sum(part["new"] or 0 for part in parts)
                                statuses = sorted({part["status"] for part in parts})
                                with ui.element("div").classes("source-line"):
                                    country_tag = SOURCE_COUNTRIES.get(name)
                                    label = f"{SOURCE_NAMES.get(name, name)} ({country_tag})" if country_tag else SOURCE_NAMES.get(name, name)
                                    ui.label(label).classes("source-name")
                                    ui.label(f"{fetched} fetched, {new} new" + ("" if statuses == ["ok"] else f" ({', '.join(statuses)})"))
                                for part in parts:
                                    if part.get("error") == "disabled":
                                        ui.label("turned off in config").classes("muted")
                                    elif part.get("error"):
                                        ui.label(f"{part['query']}: {part['error']}").classes("err")

    ctx.register_refresh(refresh)
    refresh()


def _by_source(rows: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        grouped[row["source"]].append(row)
    return grouped
