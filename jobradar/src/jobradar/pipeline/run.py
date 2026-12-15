"""Full collector run: collect, normalise, dedupe, rules, optional LLM, score, backup."""

from __future__ import annotations

import html
import json
import signal
import threading
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from jobradar.backup import backup_both
from jobradar.config import (
    COUNTRY_NAMES,
    AppConfig,
    LinkedInSource,
    Profile,
    enabled_queries,
    format_country_query,
    least_recent_queries,
)
from jobradar.db import (
    add_llm_call_rows,
    add_llm_calls,
    add_source_run,
    connect,
    finish_run,
    llm_calls_today,
    migrate,
    rows,
    start_run,
    upsert_analysis,
    upsert_job,
    utc_now,
)
from jobradar.logging_setup import log_event
from jobradar.lock import RunLock
from jobradar.models import RawJob
from jobradar.netcheck import country_ok, ip_fingerprint
from jobradar.schedule import (
    AUTOMATIC_TRIGGERS,
    daily_closed,
    in_linkedin_quiet,
    is_day_off,
    is_ready,
    linkedin_closed,
    ready_at,
    today_slot,
)
from jobradar.pipeline.dedupe import assign_canonical
from jobradar.pipeline.llm import LLMAnalyser, TokenBucket, build_user_prompt, providers_from_config
from jobradar.pipeline.normalize import (
    city_is_kept,
    collapse_ws,
    dedupe_key,
    description_sha,
    detect_language,
    norm_key_part,
    normalize_city,
)
from jobradar.notify import notify_new_jobs
from jobradar.retention import VACUUM_AFTER_ROWS, compact, purge_old_jobs, skip_forgotten
from jobradar.pipeline.rules import AGENCY_PATTERN, TITLE_EXCLUDED_PATTERN, apply_rules, title_family, title_stage
from jobradar.pipeline.scoring import merged_fields, score_job, should_skip_llm
from jobradar.sources.arbeitnow import ARBEITNOW_COUNTRIES, collect_arbeitnow
from jobradar.sources.base import describe_error
from jobradar.sources.cvee import CVEE_COUNTRIES, collect_cvee
from jobradar.sources.devitjobs import collect_devitjobs
from jobradar.sources.eures import EURES_COUNTRIES, collect_eures
from jobradar.sources.eestekhdam import EESTEKHDAM_COUNTRIES, collect_eestekhdam
from jobradar.sources.hexjobs import HEXJOBS_COUNTRIES, collect_hexjobs
from jobradar.sources.iranestekhdam import IRANESTEKHDAM_COUNTRIES, collect_iranestekhdam
from jobradar.sources.jobspy_source import INDEED_COUNTRIES, LinkedInPages, collect_jobspy
from jobradar.sources.jobtech import JOBTECH_COUNTRIES, collect_jobtech
from jobradar.sources.meetfrank import MEETFRANK_COUNTRIES, collect_meetfrank
from jobradar.sources.relocateme import RELOCATEME_COUNTRIES, collect_relocateme

SOURCE_ORDER = (
    "hexjobs",
    "devitjobs",
    "arbeitnow",
    "jobtech",
    "cvee",
    "meetfrank",
    "relocateme",
    "eures",
    "iranestekhdam",
    "eestekhdam",
    "indeed",
    "linkedin",
)
# Statuses of jobs that should get an LLM pass and have not had a valid one yet.
_PENDING_LLM = ("rules_only", "llm_failed")


def known_source_ids(conn, source: str) -> set[str]:
    """Ids whose full text is already stored, so the detail page need not be fetched again."""
    return {
        row["source_id"]
        for row in conn.execute(
            "SELECT source_id FROM jobs WHERE source = ? AND description IS NOT NULL AND description != ''",
            (source,),
        )
    }


def stop_file(data_dir: Path) -> Path:
    return data_dir / "stop.request"


def request_stop(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    stop_file(data_dir).write_text("stop\n", encoding="utf-8")


def clear_stop(data_dir: Path) -> None:
    stop_file(data_dir).unlink(missing_ok=True)


def stop_requested(data_dir: Path, event: threading.Event) -> bool:
    return event.is_set() or stop_file(data_dir).exists()


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def _age(moment: datetime, stamp: str) -> timedelta:
    return moment - _aware(datetime.fromisoformat(stamp))


# A run whose later sources were skipped because the internet / VPN dropped (2026-10-13: Indeed,
# LinkedIn and the LLM were lost for the day) is run again this long after it started, once the
# panel sees the required country again.
IP_CUT_CATCH_UP_HOURS = 1
# Runs that are not a daily run: they never stand in for one and never need catching up.
SIDE_TRIGGERS = ("retry", "trickle")


def daily_started_today(conn, config: AppConfig, now: datetime | None = None):
    """The newest run that stands for today's daily run (any trigger but a tick or a retry, Run now
    too, started at or after today's daily_at), or None. Counted from when runs started: on
    2026-10-17 a catch-up frozen by sleep finished 38 hours late."""
    slot = today_slot(config, _aware(now or datetime.now(timezone.utc)))
    if slot is None:
        return None
    side = ", ".join(f"'{trigger}'" for trigger in SIDE_TRIGGERS)
    rows = conn.execute(
        f"SELECT run_id, status, started_at, finished_at FROM runs WHERE trigger NOT IN ({side}) ORDER BY started_at DESC LIMIT 5"
    ).fetchall()
    return next((row for row in rows if _aware(datetime.fromisoformat(row["started_at"])) >= slot), None)


def daily_due(conn, config: AppConfig, now: datetime | None = None, came_up: datetime | None = None) -> bool:
    """The daily run (1.16.0, started by the panel): once a day, never on a day off, from
    schedule.daily_at and before schedule.daily_latest, and startup_delay_minutes after the
    computer came up (started or woke). 2026-10-19: it is off or asleep from 21:00 to 09:00, so a
    fixed 09:30 meant a run whenever it woke, racing the start-up."""
    moment = _aware(now or datetime.now(timezone.utc))
    slot = today_slot(config, moment)
    if slot is None or moment < slot or daily_closed(config, moment) or not is_ready(config, came_up, moment):
        return False
    return daily_started_today(conn, config, moment) is None


def catch_up_due(conn, config: AppConfig, now: datetime | None = None, came_up: datetime | None = None) -> bool:
    """True when the newest daily run was skipped by the IP check (the panel checks the IP before it
    starts one) or lost its later sources to an IP check at least IP_CUT_CATCH_UP_HOURS ago. Like
    the daily run: never on a day off, not after daily_latest, not right after the computer came up.
    (A missed day needs no catching up since 1.16.0: the daily run itself waits for the computer.)"""
    moment = _aware(now or datetime.now(timezone.utc))
    if is_day_off(config, moment) or daily_closed(config, moment) or not is_ready(config, came_up, moment):
        return False
    side = ", ".join(f"'{trigger}'" for trigger in SIDE_TRIGGERS)
    newest = conn.execute(
        f"SELECT run_id, status, started_at FROM runs WHERE trigger NOT IN ({side}) ORDER BY started_at DESC LIMIT 1"
    ).fetchone()
    if newest is None:
        return False
    if newest["status"] == "skipped":
        return True
    if _age(moment, newest["started_at"]) >= timedelta(hours=IP_CUT_CATCH_UP_HOURS):
        cut = conn.execute(
            "SELECT 1 FROM source_runs WHERE run_id = ? AND error = 'ip_check_failed' LIMIT 1", (newest["run_id"],)
        ).fetchone()
        if cut is not None:
            return True  # the connection dropped during the run and the sources after it were not asked
    return False


def _next_daily_day(config: AppConfig, moment: datetime) -> datetime | None:
    """daily_at on the next day that is not off (UTC), or None if every day is off."""
    for ahead in range(1, 8):
        slot = today_slot(config, moment + timedelta(days=ahead))
        if slot is not None:
            return slot
    return None


def schedule_state(conn, config: AppConfig, now: datetime | None = None, came_up: datetime | None = None) -> dict:
    """The daily run's state for the observer (the panel writes it to schedule_state.json):
    when the computer came up, and whether today's run is done, running, waiting (with its start),
    or not today (a day off, or the computer came up after daily_latest)."""
    moment = _aware(now or datetime.now(timezone.utc))
    ready = ready_at(config, came_up)
    stamp = lambda value: value.astimezone(timezone.utc).isoformat(timespec="seconds") if value is not None else None  # noqa: E731
    daily = {"state": "", "started_at": None, "next_start": None}
    slot = today_slot(config, moment)
    run = daily_started_today(conn, config, moment) if slot is not None else None
    if slot is None:
        daily.update(state="day_off", next_start=stamp(_next_daily_day(config, moment)))
    elif run is not None:
        daily.update(state="running" if run["finished_at"] is None else "done", started_at=run["started_at"])
    elif daily_closed(config, moment):
        daily.update(state="closed", next_start=stamp(_next_daily_day(config, moment)))
    else:
        daily.update(state="waiting", next_start=stamp(max(slot, ready or moment)))
    return {
        "came_up": stamp(came_up),
        "ready_at": stamp(ready),
        "startup_delay_minutes": config.schedule.startup_delay_minutes,
        "daily_at": config.schedule.daily_at,
        "daily_latest": config.schedule.daily_latest,
        "linkedin_until": config.schedule.linkedin_until,
        "daily": daily,
    }


def waiting_for_daily(conn, config: AppConfig, now: datetime | None = None) -> bool:
    """True while today's daily run is still to come (or running): LinkedIn's ticks wait for it.
    Not on a day off, nor once the daily window has closed without one."""
    moment = _aware(now or datetime.now(timezone.utc))
    if today_slot(config, moment) is None:
        return False
    run = daily_started_today(conn, config, moment)
    if run is None:
        return not daily_closed(config, moment)
    return run["finished_at"] is None


def linkedin_ticks(conn, limit: int = 20) -> list[dict]:
    """The newest LinkedIn ticks (trickle runs), newest first, with whether LinkedIn blocked them."""
    return [
        dict(row)
        for row in conn.execute(
            """
            SELECT r.run_id, r.started_at, r.finished_at, r.status,
                   coalesce(max(s.status = 'blocked'), 0) AS blocked, coalesce(sum(s.new), 0) AS new
            FROM runs r LEFT JOIN source_runs s ON s.run_id = r.run_id AND s.source = 'linkedin'
            WHERE r.trigger = 'trickle'
            GROUP BY r.run_id
            ORDER BY r.started_at DESC
            LIMIT ?
            """,
            (limit,),
        )
    ]


def trickle_state(conn, config: AppConfig, now: datetime | None = None, came_up: datetime | None = None) -> dict:
    """Where LinkedIn's trickle stands: on or off, the last tick, the next one, a pause after 429s.
    Ticks run every trickle_every_minutes, never on a day off or in schedule.linkedin_quiet; since
    1.16.0 also not right after the computer came up, not before the day's daily run has finished
    and none from schedule.linkedin_until (the computer sleeps at 21:00)."""
    linkedin = config.sources.linkedin
    moment = _aware(now or datetime.now(timezone.utc))
    state = {"enabled": bool(linkedin.enabled and linkedin.trickle_every_minutes > 0), "last_tick": None,
             "next_tick": None, "paused_until": None, "blocked_in_row": 0, "reason": ""}
    if not state["enabled"]:
        state["reason"] = "off" if not linkedin.enabled else "with the daily run"
        return state
    ticks = linkedin_ticks(conn)
    blocked = 0
    for tick in ticks:
        if not tick["blocked"]:
            break
        blocked += 1
    state["blocked_in_row"] = blocked
    earliest = moment
    if ticks:
        last = _aware(datetime.fromisoformat(ticks[0]["started_at"]))
        state["last_tick"] = last.isoformat(timespec="seconds")
        earliest = max(earliest, last + timedelta(minutes=linkedin.trickle_every_minutes))
        if blocked:
            hours = linkedin.long_pause_hours if blocked >= linkedin.long_pause_after_blocks else linkedin.pause_after_block_hours
            paused = last + timedelta(hours=hours)
            if paused > moment:
                state["paused_until"] = paused.isoformat(timespec="seconds")
                state["reason"] = f"LinkedIn answered 429 {blocked} time{'s' if blocked > 1 else ''} in a row"
                earliest = max(earliest, paused)
    ready = ready_at(config, came_up)
    if ready is not None and ready > earliest:
        earliest = ready
        state["reason"] = state["reason"] or f"starts {config.schedule.startup_delay_minutes} minutes after the computer is up"
    state["next_tick"] = earliest.astimezone(timezone.utc).isoformat(timespec="seconds")
    if is_day_off(config, moment):
        state["reason"] = state["reason"] or "day off"
    elif in_linkedin_quiet(config, moment):
        state["reason"] = state["reason"] or "quiet around the daily run"
    elif linkedin_closed(config, moment):
        state["reason"] = state["reason"] or f"no tick from {config.schedule.linkedin_until} (the computer sleeps at night)"
    elif waiting_for_daily(conn, config, moment):
        state["reason"] = state["reason"] or "after today's daily run"
    return state


def trickle_due(conn, config: AppConfig, now: datetime | None = None, came_up: datetime | None = None) -> bool:
    moment = _aware(now or datetime.now(timezone.utc))
    state = trickle_state(conn, config, moment, came_up)
    if not state["enabled"] or is_day_off(config, moment) or in_linkedin_quiet(config, moment):
        return False
    if linkedin_closed(config, moment) or waiting_for_daily(conn, config, moment):
        return False
    return _aware(datetime.fromisoformat(state["next_tick"])) <= moment


# A LinkedIn rate limit (429) lifted within hours when checked on 2026-10-11 (blocked at 11:18,
# open at 14:58). Only a recent block is retried; an older one is left to the next daily run.
LINKEDIN_RETRY_WINDOW_HOURS = 12


def linkedin_retry_due(conn, linkedin: LinkedInSource, now: datetime | None = None) -> bool:
    """True when LinkedIn's newest attempt was blocked less than LINKEDIN_RETRY_WINDOW_HOURS ago,
    the block and the last retry are at least retry_after_hours old, and fewer than max_retries
    retries started since the last regular LinkedIn run (one that failed early counts too)."""
    if not linkedin.enabled or linkedin.retry_after_hours <= 0 or linkedin.trickle_every_minutes > 0:
        return False
    moment = _aware(now or datetime.now(timezone.utc))
    block = conn.execute(
        """
        SELECT r.finished_at, max(s.status = 'blocked') AS blocked
        FROM runs r
        JOIN source_runs s ON s.run_id = r.run_id AND s.source = 'linkedin'
        WHERE r.finished_at IS NOT NULL
        GROUP BY r.run_id
        ORDER BY r.finished_at DESC
        LIMIT 1
        """
    ).fetchone()
    if block is None or not block["blocked"]:
        return False
    tries = conn.execute(
        """
        SELECT count(*) AS n, max(started_at) AS last FROM runs
        WHERE trigger = 'retry' AND started_at > (
            SELECT max(r.started_at) FROM runs r
            JOIN source_runs s ON s.run_id = r.run_id AND s.source = 'linkedin'
            WHERE r.trigger != 'retry'
        )
        """
    ).fetchone()
    if tries["n"] >= linkedin.max_retries:
        return False
    wait = timedelta(hours=linkedin.retry_after_hours)
    if tries["last"] and _age(moment, tries["last"]) < wait:
        return False
    return wait <= _age(moment, block["finished_at"]) < timedelta(hours=LINKEDIN_RETRY_WINDOW_HOURS)


def skip_detail_ids(conn, source: str) -> set[str]:
    """Ids whose detail page is not fetched: stored with text, or deleted by retention (their
    summary is dropped again in _store_jobs)."""
    forgotten = {row["source_id"] for row in conn.execute("SELECT source_id FROM forgotten WHERE source = ?", (source,))}
    return known_source_ids(conn, source) | forgotten


# A LinkedIn job page that came back without its text (refused, sign-in wall, empty) is opened
# once more in a later run, a few a run, while the role is new (1.15.0).
PAGE_RETRIES_PER_RUN = 3
PAGE_RETRY_DAYS = 7
PAGE_RETRY_AFTER = timedelta(hours=1)
PAGE_RESULTS_KEPT_DAYS = 30


_RETRY_STAGE_ORDER = {"A": 0, "B": 0, "C": 1, "D": 2}


def linkedin_retry_pages(conn, now: datetime | None = None, limit: int = PAGE_RETRIES_PER_RUN) -> list[dict]:
    """Stored LinkedIn jobs worth one more look at their page: the row that is scored (canonical),
    no text, found within PAGE_RETRY_DAYS, a title the page filter would open, and not tried twice
    yet; stages A and B first (his main tracks), then C, then D, the newest first. A page with no
    linkedin_pages row was opened before 1.15.0 (or not reached after a refusal): one try left."""
    moment = _aware(now or datetime.now(timezone.utc))
    since = (moment - timedelta(days=PAGE_RETRY_DAYS)).isoformat()
    tried_before = (moment - PAGE_RETRY_AFTER).isoformat()
    rows = conn.execute(
        """
        SELECT j.source_id, j.title, j.country, j.raw_json
        FROM jobs j LEFT JOIN linkedin_pages p ON p.source_id = j.source_id
        WHERE j.source = 'linkedin' AND j.canonical_id IS NULL AND (j.description IS NULL OR j.description = '')
          AND j.first_seen_at >= ?
          AND (p.source_id IS NULL OR (p.tries < 2 AND p.result NOT IN ('ok', 'gone') AND p.last_try <= ?))
        ORDER BY j.first_seen_at DESC
        """,
        (since, tried_before),
    ).fetchall()
    picked = []
    for row in rows:
        title = (row["title"] or "").casefold()
        if not title or TITLE_EXCLUDED_PATTERN.search(title) or title_family(title) == "none":
            continue  # pages the filter never opens
        raw = json.loads(row["raw_json"] or "{}")
        if raw.get("job_url"):
            picked.append({"source_id": row["source_id"], "title": row["title"], "country": row["country"], "raw": raw})
    picked.sort(key=lambda item: _RETRY_STAGE_ORDER.get(title_stage(item["title"]), 3))  # stable: newest first within
    return picked[:limit]


def record_linkedin_run(conn, run_id: str, pages: LinkedInPages, blocked: bool, now: datetime | None = None) -> bool | None:
    """Keeps what a LinkedIn collection asked and got (linkedin_runs) and each page's result
    (linkedin_pages). Returns whether the IP fingerprint differs from the last run LinkedIn did not
    block (None when either is unknown)."""
    moment = _aware(now or datetime.now(timezone.utc)).isoformat()
    previous = conn.execute(
        "SELECT ip_fingerprint FROM linkedin_runs WHERE blocked = 0 AND ip_fingerprint IS NOT NULL ORDER BY at DESC LIMIT 1"
    ).fetchone()
    changed = None
    if previous is not None and pages.ip_fingerprint:
        changed = previous["ip_fingerprint"] != pages.ip_fingerprint
    summary = pages.summary()
    conn.execute(
        """
        INSERT OR REPLACE INTO linkedin_runs (
            run_id, at, ip_fingerprint, ip_changed, blocked, searches, pages, ok, empty, refused,
            login_wall, other, skipped_known, skipped_title, skipped_family, retried, recovered
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_id, moment, pages.ip_fingerprint, None if changed is None else int(changed), int(blocked),
            summary["searches"], summary["pages"], summary["ok"], summary["empty"], summary["refused"],
            summary["login_wall"], summary["other"], summary["skipped_known"], summary["skipped_title"],
            summary["skipped_family"], summary["retried"], summary["recovered"],
        ),
    )
    for source_id, result in pages.results.items():
        # A retried page that had no row was opened once before 1.15.0: this is its second try.
        first = 2 if source_id in pages.retry_ids else 1
        conn.execute(
            """
            INSERT INTO linkedin_pages (source_id, result, tries, last_try) VALUES (?, ?, ?, ?)
            ON CONFLICT (source_id) DO UPDATE SET result = excluded.result, tries = linkedin_pages.tries + 1,
                last_try = excluded.last_try
            """,
            (source_id, result, first, moment),
        )
    cutoff = (_aware(datetime.fromisoformat(moment)) - timedelta(days=PAGE_RESULTS_KEPT_DAYS)).isoformat()
    conn.execute("DELETE FROM linkedin_pages WHERE last_try < ?", (cutoff,))
    return changed


def _ip_lost(config: AppConfig, lookup: Callable[[], str | None] | None, run_id: str, step: str) -> bool:
    """True when the public IP is no longer in run.required_country. A run takes ~40 minutes and
    the VPN can drop in between, so execute checks again before each later source and before the
    LLM; from then on nothing more is sent."""
    allowed, country = country_ok(config.run.required_country, lookup)
    if not allowed:
        log_event("ip_check_failed", run_id=run_id, country=country, required=config.run.required_country, step=step)
    return not allowed


def _purge(config: AppConfig, conn, tracker_path: Path) -> None:
    """Retention first, so deleted roles are neither collected again nor sent to the LLM.
    A failure here never fails the run."""
    try:
        tracker = connect(tracker_path)
        try:
            result = purge_old_jobs(
                conn, tracker, keep_days=config.run.keep_jobs_days, unseen_days=config.run.keep_unseen_days,
                forget_days=config.run.forget_days,
            )
        finally:
            tracker.close()
        conn.commit()
        if result["deleted_rows"] or result["forgotten_dropped"]:
            log_event("jobs_purged", **result)
        if result["deleted_rows"] >= VACUUM_AFTER_ROWS:
            compact(conn)
    except Exception as exc:
        conn.rollback()
        log_event("purge_failed", error=f"{type(exc).__name__}: {exc}"[:300])


def _default_collect(name: str, queries: list[str], config: AppConfig, conn, stop_check, pages: LinkedInPages | None = None):
    if name == "hexjobs":
        return collect_hexjobs(queries, config, known_slugs=skip_detail_ids(conn, "hexjobs"), stop_flag=stop_check)
    if name == "devitjobs":
        return collect_devitjobs(queries, config, stop_flag=stop_check)
    if name == "arbeitnow":
        return collect_arbeitnow(queries, config, stop_flag=stop_check)
    if name == "jobtech":
        return collect_jobtech(queries, config, stop_flag=stop_check)
    if name == "cvee":
        return collect_cvee(queries, config, known_ids=skip_detail_ids(conn, "cvee"), stop_flag=stop_check)
    if name == "meetfrank":
        return collect_meetfrank(queries, config, stop_flag=stop_check)
    if name == "relocateme":
        return collect_relocateme(queries, config, known_ids=skip_detail_ids(conn, "relocateme"), stop_flag=stop_check)
    if name == "eures":
        return collect_eures(queries, config, stop_flag=stop_check)
    if name == "iranestekhdam":
        return collect_iranestekhdam(queries, config, known_ids=skip_detail_ids(conn, "iranestekhdam"), stop_flag=stop_check)
    if name == "eestekhdam":
        return collect_eestekhdam(queries, config, known_ids=skip_detail_ids(conn, "eestekhdam"), stop_flag=stop_check)
    if name == "linkedin":
        retry = None
        if pages is not None:
            pages.ip_fingerprint = ip_fingerprint(config.data_dir)
            retry = linkedin_retry_pages(conn)
        return collect_jobspy(
            name, queries, config, stop_flag=stop_check, known_ids=skip_detail_ids(conn, name),
            hours_old_for=linkedin_lookback(conn, config, queries), pages=pages, retry_pages=retry,
        )
    if name == "indeed":
        return collect_jobspy(name, queries, config, stop_flag=stop_check)
    raise RuntimeError(f"Unknown source: {name}")


def _last_collected(conn, source: str) -> dict[str, str]:
    """Query -> start of the newest run that finished it or rotated past repeated blocks.

    A query counts as done when status is 'ok', when a blocked run still fetched search results
    (only a detail page hit 429), or when it has been blocked 2+ times since its last 'ok' so
    a single rate-limited query cannot freeze trickle rotation across all countries for weeks."""
    if conn is None:
        return {}
    done: dict[str, str] = {
        row["query"]: row["started"]
        for row in conn.execute(
            """
            SELECT s.query, max(r.started_at) AS started
            FROM source_runs s JOIN runs r ON r.run_id = s.run_id
            WHERE s.source = ? AND (s.status = 'ok' OR (s.status = 'blocked' AND s.fetched > 0))
            GROUP BY s.query
            """,
            (source,),
        )
    }
    for row in conn.execute(
        """
        SELECT s.query, count(*) AS blocks, max(r.started_at) AS last_block
        FROM source_runs s JOIN runs r ON r.run_id = s.run_id
        WHERE s.source = ? AND s.status = 'blocked'
          AND r.started_at > coalesce(
              (SELECT max(r2.started_at) FROM source_runs s2 JOIN runs r2 ON r2.run_id = s2.run_id
               WHERE s2.source = ? AND s2.query = s.query AND s2.status = 'ok'),
              ''
          )
        GROUP BY s.query
        HAVING count(*) >= 2
        """,
        (source, source),
    ):
        if row["last_block"] > done.get(row["query"], ""):
            done[row["query"]] = row["last_block"]
    return done


# LinkedIn runs each query only every few days (max_queries_per_run of all queries), so a fixed
# run.hours_old (48) missed what was posted in between. The look-back reaches back to the query's
# last full collection, at most this long (a LinkedIn job is kept run.keep_jobs_days, 14).
LINKEDIN_MAX_LOOKBACK_HOURS = 168


def linkedin_lookback(conn, config: AppConfig, queries: list[str], now: datetime | None = None) -> dict[str, int]:
    """Query -> hours to look back: since its last full collection plus 2 h of overlap, at least
    run.hours_old, at most LINKEDIN_MAX_LOOKBACK_HOURS (also for a query never collected)."""
    moment = _aware(now or datetime.now(timezone.utc))
    last = _last_collected(conn, "linkedin")
    hours = {}
    for query in queries:
        if query in last:
            since = int(_age(moment, last[query]).total_seconds() // 3600) + 2
            hours[query] = max(config.run.hours_old, min(LINKEDIN_MAX_LOOKBACK_HOURS, since))
        else:
            hours[query] = LINKEDIN_MAX_LOOKBACK_HOURS
    return hours


def _interleave(groups: list[list[str]]) -> list[str]:
    """Round-robin items across country lists so detail budgets and trickle ticks cover every country."""
    out: list[str] = []
    for index in range(max((len(group) for group in groups), default=0)):
        for group in groups:
            if index < len(group):
                out.append(group[index])
    return out


def _queries_for(name: str, config: AppConfig, conn=None, cap: int | None = None) -> list[str]:
    pairs = enabled_queries(config)
    all_texts = [query for _stage, _lang, query in pairs]
    en_texts = [query for _stage, lang, query in pairs if lang == "en"]
    active = config.locations.active_countries
    default = config.locations.country.upper()

    def _for_country(country: str) -> list[str]:
        base = all_texts if country == "PL" else en_texts
        return [format_country_query(country, query, default) for query in base]

    if name == "hexjobs":
        countries = [cc for cc in active if cc in HEXJOBS_COUNTRIES]
        interleaved = _interleave([_for_country(cc) for cc in countries])
        limit = cap if cap is not None else config.sources.hexjobs.max_queries_per_run
        return least_recent_queries(interleaved, limit, _last_collected(conn, "hexjobs"))
    if name == "devitjobs":
        boards = {k.upper(): v for k, v in config.sources.devitjobs.boards.items()}
        out = []
        for cc in active:
            if cc in boards:
                host = boards[cc].split("//")[-1].strip("/")
                out.append(format_country_query(cc, host, default))
        return out
    if name == "arbeitnow":
        return [format_country_query("DE", "arbeitnow", default)] if any(cc in ARBEITNOW_COUNTRIES for cc in active) else []
    if name == "jobtech":
        return _for_country("SE") if any(cc in JOBTECH_COUNTRIES for cc in active) else []
    if name == "cvee":
        return [format_country_query("EE", "cv.ee", default)] if any(cc in CVEE_COUNTRIES for cc in active) else []
    if name == "meetfrank":
        return [format_country_query(cc, "meetfrank", default) for cc in active if cc in MEETFRANK_COUNTRIES]
    if name == "relocateme":
        return [format_country_query(cc, "relocate.me", default) for cc in active if cc in RELOCATEME_COUNTRIES]
    if name == "eures":
        countries = [cc for cc in active if cc in EURES_COUNTRIES]
        interleaved = _interleave([_for_country(cc) for cc in countries])
        limit = cap if cap is not None else config.sources.eures.max_queries_per_run
        return least_recent_queries(interleaved, limit, _last_collected(conn, "eures"))
    if name == "iranestekhdam":
        if not any(cc in IRANESTEKHDAM_COUNTRIES for cc in active):
            return []
        return [format_country_query("IR", cat, default) for cat in config.sources.iranestekhdam.categories]
    if name == "eestekhdam":
        if not any(cc in EESTEKHDAM_COUNTRIES for cc in active):
            return []
        out = [format_country_query("IR", "e-estekhdam-it", default)]
        if config.sources.eestekhdam.include_gov:
            out.append(format_country_query("IR", "e-estekhdam-gov", default))
        return out
    if name == "indeed":
        countries = [cc for cc in active if cc in INDEED_COUNTRIES]
        interleaved = _interleave([_for_country(cc) for cc in countries])
        limit = cap if cap is not None else config.sources.indeed.max_queries_per_run
        return least_recent_queries(interleaved, limit, _last_collected(conn, "indeed"))
    if name == "linkedin":
        countries = [cc for cc in active if cc != "IR"]
        interleaved = _interleave([_for_country(cc) for cc in countries])
        limit = cap if cap is not None else config.sources.linkedin.max_queries_per_run
        return least_recent_queries(interleaved, limit, _last_collected(conn, "linkedin"))
    return all_texts


# The daily run and a catch-up wait this long for a LinkedIn tick (a few minutes) to finish
# instead of giving up; ticks and retries do not wait.
LOCK_WAIT_MINUTES = 15
LOCK_WAIT_TRIGGERS = ("scheduler", "catch_up")
_sleep = time.sleep
# Wall clock for run deadlines (tests replace it).
_wall = time.time


def _acquire(lock: RunLock, trigger: str) -> bool:
    if lock.acquire():
        return True
    if trigger not in LOCK_WAIT_TRIGGERS:
        return False
    log_event("lock_wait", trigger=trigger, minutes=LOCK_WAIT_MINUTES)
    give_up = _wall() + LOCK_WAIT_MINUTES * 60
    while _wall() < give_up:
        _sleep(15)
        if lock.acquire():
            return True
    return False


def _store_jobs(conn, config: AppConfig, jobs: list[RawJob]) -> tuple[int, set[str], int]:
    """Returns (new rows, dedupe keys touched, rows dropped as copies of a role deleted by retention)."""
    inserted = 0
    dropped = 0
    keys: set[str] = set()
    aliases = config.locations.city_aliases
    for raw in jobs:
        raw.title = collapse_ws(html.unescape(raw.title or ""))
        raw.company = collapse_ws(html.unescape(raw.company or "")) or None
        city = normalize_city(raw.city, aliases)
        target_cities = config.locations.cities_for(raw.country or config.locations.country)
        if target_cities and not city_is_kept(city, target_cities, aliases, config.locations.keep_unknown_city):
            continue
        language = detect_language(raw.description or raw.title)
        sha = description_sha(raw.description)
        key = dedupe_key(raw.company, raw.title, city, raw.country)
        old = conn.execute(
            "SELECT dedupe_key FROM jobs WHERE source = ? AND source_id = ?", (raw.source, raw.source_id)
        ).fetchone()
        if old is None and skip_forgotten(conn, raw.source, raw.source_id, key):
            dropped += 1
            continue  # deleted by retention: not new again while it is remembered
        if old is not None and old["dedupe_key"] != key:
            keys.add(old["dedupe_key"])  # the group it leaves needs a canonical row again
        if upsert_job(
            conn,
            raw,
            city=city,
            posting_lang=language,
            description_sha=sha,
            dedupe_key=key,
        ):
            inserted += 1
        keys.add(key)
    return inserted, keys, dropped


_CANONICAL_JOBS_SQL = """
    SELECT id, title, company, country, location_raw, description, description_sha, posting_lang,
           work_mode_raw, contract_raw, tags_json, dedupe_key
    FROM jobs
    WHERE canonical_id IS NULL
"""


def _job_rules(job: dict, profile: Profile) -> tuple[dict, list]:
    """Apply the rules to one stored job row. Returns (rules, tags)."""
    import json

    tags = []
    if job.get("tags_json"):
        try:
            tags = json.loads(job["tags_json"])
        except json.JSONDecodeError:
            tags = []
    if not isinstance(tags, list):
        tags = []
    extra = " ".join(part for part in (job.get("contract_raw") or "", " ".join(tags)) if part)
    rules = apply_rules(
        title=job["title"] or "",
        description=job.get("description"),
        posting_lang=job.get("posting_lang") or "other",
        profile=profile,
        extra_text=extra,
        work_mode_raw=job.get("work_mode_raw") or "",
        country=job.get("country") or "",
    )
    return rules, tags


def foreigner_companies(conn, config: AppConfig) -> set[str]:
    """Company keys (norm_key_part) that state relocation / visa / work permit in any stored
    post, plus scoring.sponsor_companies. Recruitment agencies are left out of the first part.
    Built from stored analyses, so a statement found in this run counts from the next one."""
    import json

    listed = {key for key in (norm_key_part(name) for name in config.scoring.sponsor_companies) if key}
    found: set[str] = set()
    refused: set[str] = set()  # a post of this company refuses sponsorship: no company-wide bonus
    query = """
        SELECT j.company, a.rules_json, a.llm_json
        FROM jobs j JOIN analysis a ON a.job_id = j.id
        WHERE j.company IS NOT NULL AND j.company != ''
    """
    for row in rows(conn, query):
        key = norm_key_part(row["company"])
        if not key or AGENCY_PATTERN.search(row["company"].casefold()):
            continue
        rules = json.loads(row["rules_json"] or "{}")
        if rules.get("no_sponsorship"):
            refused.add(key)
            continue
        llm = json.loads(row["llm_json"]) if row["llm_json"] else None
        if merged_fields(rules, llm).get("foreigners_signal"):
            found.add(key)
    return listed | (found - refused)


def _company_signal(job: dict, companies: set[str]) -> bool:
    key = norm_key_part(job.get("company"))
    return bool(key) and key in companies


def _analyse(
    conn, config: AppConfig, profile: Profile, *, use_llm: bool, stop_check, limit: int | None = None,
    deadline: float | None = None, llm_keys: set[str] | None = None,
) -> tuple[int, int]:
    """Score canonical jobs. Returns (analysed, scored at least 70). deadline (time.time): no new
    LLM call starts after it; the rest are scored like a spent daily budget. llm_keys: only roles
    with these dedupe keys may call the LLM (a LinkedIn tick pays for its own finds only)."""
    past_deadline = False
    canonical = rows(conn, _CANONICAL_JOBS_SQL)
    companies = foreigner_companies(conn, config)
    prepared = []
    for job in canonical:
        rules, tags = _job_rules(job, profile)
        signal = _company_signal(job, companies)
        rules_score, _ = score_job(rules, None, job.get("posting_lang"), config.scoring, company_signal=signal)
        prepared.append((rules_score, job, rules, tags))
    # Jobs with no LLM result come first (highest rules score first); stored results that are
    # stale (new prompt_version or changed text) are refreshed with the budget that is left.
    with_llm = {row["job_id"] for row in rows(conn, "SELECT job_id FROM analysis WHERE llm_json IS NOT NULL")}
    prepared.sort(key=lambda item: (item[1]["id"] in with_llm, -item[0]))
    if limit is not None:
        prepared = prepared[:limit]

    zone = ZoneInfo(config.run.timezone)
    day = datetime.now(zone).strftime("%Y-%m-%d")
    analyser = None
    if use_llm and config.llm.enabled:
        clients = providers_from_config(config.llm)
        if clients:
            analyser = LLMAnalyser(
                clients,
                prompt_version=config.llm.prompt_version,
                bucket=TokenBucket(config.llm.requests_per_minute),
            )
        else:
            log_event("llm_disabled", reason="no provider key is set")
    profile_yaml = yaml.safe_dump(profile.model_dump(exclude={"quick_copy"}), allow_unicode=True, sort_keys=False)
    high = 0
    for rules_score, job, rules, tags in prepared:
        if stop_check():
            break
        existing = conn.execute("SELECT * FROM analysis WHERE job_id = ?", (job["id"],)).fetchone()
        cached_llm = None
        provider = None
        model = None
        used = 0
        status = "rules_only"
        if should_skip_llm(rules, rules_score, config.scoring.llm_skip_below_rules_score):
            status = "skipped"
        elif analyser is not None and not analyser.stopped and (llm_keys is None or job.get("dedupe_key") in llm_keys):
            cache_ok = (
                existing is not None
                and existing["prompt_version"] == config.llm.prompt_version
                and existing["analysed_sha"]
                and existing["analysed_sha"] == job.get("description_sha")
                and existing["llm_json"]
            )
            if cache_ok:
                import json
                cached_llm = json.loads(existing["llm_json"])
                provider = existing["llm_provider"]
                model = existing["llm_model"]
                status = "llm"
            else:
                remaining = config.llm.max_calls_per_day - llm_calls_today(conn, day)
                if not past_deadline and deadline is not None and _wall() > deadline:
                    past_deadline = True
                    log_event("llm_time_limit", minutes=config.run.llm_stop_after_minutes)
                if remaining <= 0 or past_deadline:
                    status = "rules_only"
                else:
                    description = (job.get("description") or "")[: config.llm.max_description_chars]
                    job_country = job.get("country")
                    country_label = COUNTRY_NAMES.get((job_country or "").upper(), job_country) if job_country else None
                    prompt = build_user_prompt(
                        profile_yaml,
                        job["title"] or "",
                        job.get("company"),
                        job.get("location_raw"),
                        tags if isinstance(tags, list) else [],
                        description,
                        country=country_label,
                    )
                    before = analyser.calls
                    payload, provider, model, status = analyser.analyse(prompt)
                    used = analyser.calls - before
                    if used:
                        add_llm_calls(conn, day, used)
                    add_llm_call_rows(conn, day, job["id"], analyser.take_usage())
                    cached_llm = payload
                    if status != "llm":
                        status = "llm_failed"
        stale = False
        if status in (*_PENDING_LLM, "skipped") and existing is not None and existing["llm_json"]:
            # No fresh result (budget spent, call failed, LLM off) or the rules now skip the job:
            # keep the stored result rather than drop a paid analysis, as rescore does. Its old
            # prompt_version / sha make the next run retry when the job is not skipped.
            import json

            cached_llm = json.loads(existing["llm_json"])
            provider = existing["llm_provider"]
            model = existing["llm_model"]
            status = "llm"
            stale = True
        final_score, breakdown = score_job(
            rules,
            cached_llm,
            job.get("posting_lang"),
            config.scoring,
            pending_llm=status in _PENDING_LLM,
            company_signal=_company_signal(job, companies),
        )
        if final_score >= 70:
            high += 1
        view_stage = rules["stage"]
        view_family = rules["role_family"]
        if cached_llm:
            view_stage = cached_llm.get("stage") or view_stage
            view_family = cached_llm.get("role_family") or view_family
        upsert_analysis(
            conn,
            job_id=job["id"],
            rules=rules,
            llm=cached_llm,
            llm_provider=provider,
            llm_model=model,
            prompt_version=existing["prompt_version"] if stale else (config.llm.prompt_version if cached_llm else None),
            analysed_sha=existing["analysed_sha"] if stale else (job.get("description_sha") if cached_llm else None),
            stage=view_stage,
            role_family=view_family,
            score=final_score,
            breakdown=breakdown,
            status=status,
            analysed_at=utc_now(),
        )
        if used:
            # Paid calls count against the daily quota: keep them and their result
            # even if the run is killed later (task time limit, laptop shut).
            conn.commit()
    return len(prepared), high


def rescore_all(conn, config: AppConfig, profile: Profile) -> int:
    """Recompute dedupe keys, canonical rows, rules and scores from stored job fields.

    Never calls an LLM. Stored LLM results are reused as they are. Returns the
    number of canonical jobs scored.
    """
    import json

    for job in rows(conn, "SELECT id, company, title, city, country, dedupe_key FROM jobs"):
        # Old rows may hold HTML entities in names ("P&amp;P Solutions").
        title = collapse_ws(html.unescape(job["title"] or ""))
        company = collapse_ws(html.unescape(job["company"] or "")) or None
        if (title, company) != (job["title"], job["company"]):
            conn.execute("UPDATE jobs SET title = ?, company = ? WHERE id = ?", (title, company, job["id"]))
            job = {**job, "title": title, "company": company}
        # Re-normalise stored cities too, so normalize_city fixes reach old rows.
        city = normalize_city(job["city"], config.locations.city_aliases)
        if city != job["city"]:
            conn.execute("UPDATE jobs SET city = ? WHERE id = ?", (city, job["id"]))
        key = dedupe_key(job["company"], job["title"], city, job["country"])
        if key != job["dedupe_key"]:
            conn.execute("UPDATE jobs SET dedupe_key = ? WHERE id = ?", (key, job["id"]))
    assign_canonical(conn)

    updated = 0
    companies = foreigner_companies(conn, config)
    for job in rows(conn, _CANONICAL_JOBS_SQL):
        rules, _tags = _job_rules(job, profile)
        signal = _company_signal(job, companies)
        existing = conn.execute("SELECT * FROM analysis WHERE job_id = ?", (job["id"],)).fetchone()
        llm = json.loads(existing["llm_json"]) if existing is not None and existing["llm_json"] else None
        if existing is not None and existing["status"] in ("llm", "llm_failed"):
            status = existing["status"]
        else:
            rules_score, _ = score_job(rules, None, job.get("posting_lang"), config.scoring, company_signal=signal)
            skip = should_skip_llm(rules, rules_score, config.scoring.llm_skip_below_rules_score)
            status = "skipped" if skip else "rules_only"
        final, breakdown = score_job(
            rules, llm, job.get("posting_lang"), config.scoring, pending_llm=status in _PENDING_LLM, company_signal=signal
        )
        stage = (llm or {}).get("stage") or rules["stage"]
        family = (llm or {}).get("role_family") or rules["role_family"]
        upsert_analysis(
            conn,
            job_id=job["id"],
            rules=rules,
            llm=llm,
            llm_provider=existing["llm_provider"] if existing is not None else None,
            llm_model=existing["llm_model"] if existing is not None else None,
            prompt_version=existing["prompt_version"] if existing is not None else None,
            analysed_sha=existing["analysed_sha"] if existing is not None else None,
            stage=stage,
            role_family=family,
            score=final,
            breakdown=breakdown,
            status=status,
            analysed_at=existing["analysed_at"] if existing is not None else utc_now(),
        )
        updated += 1
    return updated


def execute(
    config: AppConfig,
    profile: Profile,
    *,
    trigger: str = "cli",
    sources: list[str] | None = None,
    no_llm: bool = False,
    install_signals: bool = False,
    collectors: dict | None = None,
    country_lookup: Callable[[], str | None] | None = None,
) -> int:
    """Run the pipeline. Exit 0 ok (or a day off), 1 fatal, 2 partial, 3 skipped (IP not in
    run.required_country), 4 lock held.

    trigger "trickle" is one LinkedIn tick: LinkedIn alone, trickle_queries searches, the LLM only
    for the jobs it found, no backup. While ticks are on, the other runs leave LinkedIn out."""
    data_dir = config.data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    if trigger in AUTOMATIC_TRIGGERS and is_day_off(config):
        # Not recorded as a run: a skipped run would make the panel catch up.
        log_event("day_off", trigger=trigger, days_off=config.schedule.days_off)
        return 0
    trickle = trigger == "trickle"
    linkedin = config.sources.linkedin
    if trickle:
        sources = ["linkedin"]
    lock = RunLock(config.lock_path)
    if not _acquire(lock, trigger):
        log_event("lock_held", trigger=trigger, lock=str(config.lock_path))
        return 4
    stop = threading.Event()
    if install_signals:
        signal.signal(signal.SIGTERM, lambda *_args: stop.set())
        signal.signal(signal.SIGINT, lambda *_args: stop.set())
    clear_stop(data_dir)
    run_id = uuid.uuid4().hex
    code = 1
    conn = None
    try:
        jobs_path, tracker_path = migrate(data_dir)
        conn = connect(jobs_path, wal=True)
        if trigger == "scheduler":
            done = daily_started_today(conn, config)
            if done is not None:
                # Once a day (1.16.0, the panel starts it): a second one, e.g. from the retired
                # "JobRadar daily" Windows task if it were installed again, is left out.
                log_event("daily_done", trigger=trigger, run_id=done["run_id"], started_at=done["started_at"])
                return 0
        started = utc_now()
        # Wall-clock deadlines (time.time), not monotonic: the monotonic clock stands still while
        # the computer sleeps, so a run frozen overnight carried on for hours after waking.
        began = _wall()
        minutes = config.run.llm_stop_after_minutes
        run_deadline = began + config.run.max_run_minutes * 60 if config.run.max_run_minutes > 0 else None
        llm_deadline = began + minutes * 60 if minutes > 0 else None
        if run_deadline is not None:
            llm_deadline = min(llm_deadline, run_deadline) if llm_deadline is not None else run_deadline
        timed_out = {"logged": False}

        def out_of_time() -> bool:
            late = run_deadline is not None and _wall() > run_deadline
            if late and not timed_out["logged"]:
                timed_out["logged"] = True
                log_event("run_time_limit", run_id=run_id, minutes=config.run.max_run_minutes)
            return late

        start_run(conn, run_id, trigger, started)
        conn.commit()
        log_event("run_start", run_id=run_id, trigger=trigger, sources=sources or list(SOURCE_ORDER))
        allowed, country = country_ok(config.run.required_country, country_lookup)
        if not allowed:
            # VPN down or the lookup failed: no board, API key or LLM is used from this IP.
            log_event("ip_check_failed", run_id=run_id, country=country, required=config.run.required_country)
            finish_run(conn, run_id, "skipped", utc_now())
            conn.commit()
            log_event("run_finished", run_id=run_id, status="skipped", new=0, scored_ge_70=0, exit=3)
            return 3
        _purge(config, conn, tracker_path)
        selected = [name for name in SOURCE_ORDER if sources is None or name in sources]
        unknown = [name for name in (sources or []) if name not in SOURCE_ORDER]
        if unknown:
            raise RuntimeError(f"Unknown source: {', '.join(unknown)}")
        problems = False
        new_total = 0
        touched: set[str] = set()
        collected = False  # a source went online, so the IP is checked again before the next step
        offline = False  # the IP left required_country during the run: nothing more is sent
        enabled_map = {name: getattr(config.sources, name).enabled for name in SOURCE_ORDER}
        for name in selected:
            if stop_requested(data_dir, stop):
                problems = True
                add_source_run(conn, run_id=run_id, source=name, query="*", fetched=0, new=0, status="skipped", duration_ms=0, error="stopped")
                continue
            if not enabled_map[name]:
                # Disabled on purpose: recorded as skipped, but the run stays ok.
                add_source_run(conn, run_id=run_id, source=name, query="*", fetched=0, new=0, status="skipped", duration_ms=0, error="disabled")
                log_event("source_done", run_id=run_id, source=name, status="skipped", fetched=0, new=0)
                continue
            if name == "linkedin" and linkedin.trickle_every_minutes > 0 and not trickle and sources is None:
                # Collected by its own ticks through the day; the run stays ok.
                add_source_run(conn, run_id=run_id, source=name, query="*", fetched=0, new=0, status="skipped", duration_ms=0, error="trickle")
                log_event("source_done", run_id=run_id, source=name, status="skipped", fetched=0, new=0)
                continue
            if out_of_time():
                problems = True
                add_source_run(conn, run_id=run_id, source=name, query="*", fetched=0, new=0, status="skipped", duration_ms=0, error="time limit")
                log_event("source_done", run_id=run_id, source=name, status="skipped", fetched=0, new=0)
                continue
            queries = _queries_for(name, config, conn, cap=linkedin.trickle_queries if trickle else None)
            if not queries:
                add_source_run(conn, run_id=run_id, source=name, query="*", fetched=0, new=0, status="ok", duration_ms=0, error=None)
                continue
            if collected and not offline:
                offline = _ip_lost(config, country_lookup, run_id, name)
            if offline:
                problems = True
                add_source_run(conn, run_id=run_id, source=name, query="*", fetched=0, new=0, status="skipped", duration_ms=0, error="ip_check_failed")
                log_event("source_done", run_id=run_id, source=name, status="skipped", fetched=0, new=0)
                continue
            collected = True

            def _check(name=name):
                return stop_requested(data_dir, stop) or out_of_time()

            pages = LinkedInPages() if name == "linkedin" else None
            try:
                if collectors and name in collectors:
                    outcomes = collectors[name](queries, config, conn, _check)
                else:
                    outcomes = _default_collect(name, queries, config, conn, _check, pages=pages)
            except Exception as exc:
                problems = True
                add_source_run(
                    conn, run_id=run_id, source=name, query="*", fetched=0, new=0,
                    status="error", duration_ms=0, error=describe_error(exc)[:500],
                )
                log_event("source_done", run_id=run_id, source=name, status="error", error=describe_error(exc)[:300])
                continue
            source_new = 0
            source_forgotten = 0
            for outcome in outcomes:
                if outcome.status != "ok":
                    problems = True
                inserted, keys, forgotten = _store_jobs(conn, config, outcome.jobs)
                new_total += inserted
                source_new += inserted
                source_forgotten += forgotten
                touched.update(keys)
                add_source_run(
                    conn,
                    run_id=run_id,
                    source=name,
                    query=outcome.query,
                    fetched=outcome.fetched,
                    new=inserted,
                    status=outcome.status,
                    duration_ms=outcome.duration_ms,
                    error=outcome.error,
                )
            if pages is not None and pages.used():
                blocked = any(item.status == "blocked" for item in outcomes)
                changed = record_linkedin_run(conn, run_id, pages, blocked)
                log_event("linkedin_pages", run_id=run_id, ip=pages.ip_fingerprint, ip_changed=changed, blocked=blocked, stopped=pages.stopped, **pages.summary())
            conn.commit()
            log_event(
                "source_done",
                run_id=run_id,
                source=name,
                status="partial" if any(item.status != "ok" for item in outcomes) else "ok",
                fetched=sum(item.fetched for item in outcomes),
                new=source_new,
                forgotten=source_forgotten,
            )
        if touched:
            assign_canonical(conn, touched)
        else:
            assign_canonical(conn)
        conn.commit()
        # Again after collecting: a role first found now but posted on the board before the window
        # is dropped before the LLM is paid for it.
        _purge(config, conn, tracker_path)
        use_llm = not no_llm and config.llm.enabled
        if use_llm and collected and not offline:
            offline = _ip_lost(config, country_lookup, run_id, "llm")
        if offline:
            # Rules-only scoring is offline; new jobs wait for the LLM until the next run.
            problems = True
            use_llm = False
        if not stop_requested(data_dir, stop):
            _analysed, high = _analyse(
                conn,
                config,
                profile,
                use_llm=use_llm,
                stop_check=lambda: stop_requested(data_dir, stop),
                deadline=llm_deadline,
                llm_keys=touched if trickle else None,
            )
        else:
            high = 0
            problems = True
        conn.commit()
        stopped = stop_requested(data_dir, stop)
        status = "partial" if problems or stopped else "ok"
        try:
            if not trickle:  # 16 ticks a day would each copy both databases
                backup_both(data_dir, config.run.timezone, config.run.backups_keep)
        except Exception as exc:
            log_event("backup_failed", run_id=run_id, error=str(exc)[:300])
            status = "failed"
            code = 1
        else:
            code = 2 if status == "partial" else 0
        finish_run(conn, run_id, status, utc_now())
        conn.commit()
        log_event("run_finished", run_id=run_id, status=status, new=new_total, scored_ge_70=high, exit=code)
        if config.notify.enabled and trigger in config.notify.triggers and status != "failed":
            try:
                notify_new_jobs(
                    conn,
                    started,
                    min_score=config.notify.min_score,
                    max_listed=config.notify.max_listed,
                    url=f"http://{config.panel.host}:{config.panel.port}/",
                )
            except Exception as exc:  # a toast must never change the run result
                log_event("notify_failed", error=type(exc).__name__)
        return code
    except Exception as exc:
        log_event("run_failed", run_id=run_id, error=str(exc)[:500])
        if conn is not None:
            try:
                finish_run(conn, run_id, "failed", utc_now())
                conn.commit()
            except Exception:
                pass
        return 1
    finally:
        if conn is not None:
            conn.close()
        lock.release()


