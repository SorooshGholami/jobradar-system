"""Headline numbers, new jobs per day, and the application funnel."""

from collections import defaultdict

from nicegui import ui

from jobradar_panel.layout import frame, short_date
from jobradar_panel.store import PIPELINE

# Midnight Neon categorical slots matched to Observer's dark glass surface (#141729).
SOURCE_COLORS = {
    "hexjobs": "#8a8fff",
    "devitjobs": "#60a5fa",
    "arbeitnow": "#a78bfa",
    "jobtech": "#38bdf8",
    "cvee": "#34d399",
    "meetfrank": "#f472b6",
    "relocateme": "#2dd4bf",
    "eures": "#fb923c",
    "iranestekhdam": "#10b981",
    "eestekhdam": "#06b6d4",
    "indeed": "#7cf0c8",
    "linkedin": "#ffb3dc",
}
SINGLE = "#8a8fff"
SURFACE = "#262d56"
TEXT = "#f7f8ff"
MUTED = "#b4bce0"
GRID = "rgba(226, 234, 255, 0.12)"


def render(ctx) -> None:
    content = frame(ctx, "Dashboard")
    jobs = [job for job in ctx.store.canonical_jobs() if job.get("status") != "hidden"]
    counts = ctx.store.counts()
    high = ctx.config.panel.score_colors.high
    with content:
        with ui.element("section").classes("grid-2"):
            _stat("Jobs scoring " + str(high) + " or more", str(sum(1 for job in jobs if (job.get("score") or 0) >= high)), "in the inbox right now")
            if counts["applied"]:
                _stat("Response rate", f"{counts['response_rate']:.0%}", f"interviews and offers out of {counts['applied']} applied")
            else:
                _stat("Response rate", "–", "shows up after your first application")
        with ui.element("section").classes("panel"):
            with ui.element("div").classes("panel-head"):
                ui.label("New jobs per day").classes("title")
                ui.label("last 30 days, by source").classes("muted")
            ui.echart(_daily(ctx)).classes("w-full h-72")
        with ui.element("section").classes("grid-2"):
            with ui.element("div").classes("panel"):
                ui.label("Applications by stage").classes("title")
                ui.echart(_stages(counts)).classes("w-full h-64")
            with ui.element("div").classes("panel"):
                ui.label("From found to offer").classes("title")
                ui.echart(_funnel(jobs)).classes("w-full h-64")


def _stat(label: str, value: str, note: str) -> None:
    with ui.element("div").classes("panel"):
        ui.label(label).classes("muted")
        ui.label(value).classes("stat")
        ui.label(note).classes("muted")


def _axis(**extra):
    return {
        "axisLabel": {"color": MUTED, "fontFamily": "Outfit, Vazirmatn, sans-serif"},
        "axisLine": {"lineStyle": {"color": GRID}},
        "axisTick": {"show": False},
        "splitLine": {"lineStyle": {"color": GRID}},
        **extra,
    }


def _base(series, legend=False):
    return {
        "backgroundColor": "transparent",
        "textStyle": {"fontFamily": "Outfit, Vazirmatn, sans-serif", "color": TEXT},
        "grid": {"left": 8, "right": 16, "top": 40 if legend else 16, "bottom": 8, "containLabel": True},
        "tooltip": {
            "trigger": "axis",
            "axisPointer": {"type": "shadow", "shadowStyle": {"color": "rgba(138, 143, 255, 0.08)"}},
            "backgroundColor": "rgba(34, 42, 84, 0.94)",
            "borderColor": "rgba(226, 234, 255, 0.22)",
            "extraCssText": "border-radius: 12px; box-shadow: 0 16px 40px -12px rgba(4, 5, 14, 0.7);",
            "textStyle": {"color": TEXT, "fontFamily": "Outfit, Vazirmatn, sans-serif"},
        },
        "legend": {"show": legend, "top": 0, "left": 0, "icon": "roundRect", "itemWidth": 10, "itemHeight": 10, "textStyle": {"color": MUTED}},
        "animationDuration": 700,
        "animationEasing": "cubicOut",
        "series": series,
    }


def _daily(ctx):
    rows = ctx.store.daily_new(30)
    days = sorted({row["day"] for row in rows})
    by_source = defaultdict(lambda: {day: 0 for day in days})
    for row in rows:
        by_source[row["source"]][row["day"]] = row["n"]
    order = [name for name in SOURCE_COLORS if name in by_source] + [name for name in by_source if name not in SOURCE_COLORS]
    # Label only segments tall enough to hold the number; the tooltip has every value.
    tallest = max((sum(by_source[source][day] for source in by_source) for day in days), default=0)
    threshold = max(1, round(tallest * 0.12))
    series = [
        {
            "name": source,
            "type": "bar",
            "stack": "jobs",
            "barMaxWidth": 44,
            "data": [by_source[source][day] for day in days],
            # 2px surface gap between stacked segments
            "itemStyle": {"color": SOURCE_COLORS.get(source, MUTED), "borderColor": SURFACE, "borderWidth": 2, "borderRadius": 4},
            # Values on segments big enough to hold them (white reads on all four fills).
            "label": {"show": True, "position": "inside", "color": "#ffffff", "fontWeight": 700, ":formatter": f"p => p.value >= {threshold} ? p.value : ''"},
            "emphasis": {"focus": "series"},
        }
        for source in order
    ]
    option = _base(series, legend=True)
    option["xAxis"] = _axis(type="category", data=[short_date(day) for day in days] or ["no data"])
    option["yAxis"] = _axis(type="value", minInterval=1)
    return option


def _stages(counts):
    labels = [label.title() for label in PIPELINE]
    data = [counts["by_status"].get(label, 0) for label in PIPELINE]
    option = _base([{
        "type": "bar",
        "name": "applications",
        "barMaxWidth": 36,
        "data": data,
        "itemStyle": {"color": SINGLE, "borderRadius": [4, 4, 0, 0]},
        "label": {"show": True, "position": "top", "color": MUTED},
    }])
    option["xAxis"] = _axis(type="category", data=labels)
    option["yAxis"] = _axis(type="value", minInterval=1)
    return option


def _funnel(jobs):
    def has(*names):
        return sum(1 for job in jobs if job.get("status") in names)

    steps = [
        ("Found", len(jobs)),
        ("Applied", has("applied", "interview", "offer", "rejected")),
        ("Interview", has("interview", "offer")),
        ("Offer", has("offer")),
    ]
    # Horizontal bars read better than a funnel shape: lengths are comparable.
    option = _base([{
        "type": "bar",
        "name": "jobs",
        "barMaxWidth": 22,
        "data": [value for _name, value in reversed(steps)],
        "itemStyle": {"color": SINGLE, "borderRadius": [0, 4, 4, 0]},
        "label": {"show": True, "position": "right", "color": MUTED},
    }])
    option["xAxis"] = _axis(type="value", minInterval=1)
    option["yAxis"] = _axis(type="category", data=[name for name, _value in reversed(steps)])
    return option
