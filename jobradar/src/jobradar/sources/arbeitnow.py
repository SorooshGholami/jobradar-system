"""Arbeitnow public job board API collector (Germany & European English/visa tech jobs).

Endpoint: https://www.arbeitnow.com/api/job-board-api (public, keyless JSON).
Returns full HTML descriptions in paginated pages of ~100-300 jobs.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from bs4 import BeautifulSoup

from jobradar.config import AppConfig, parse_country_query
from jobradar.models import RawJob
from jobradar.pipeline.rules import TITLE_EXCLUDED_PATTERN, title_family
from jobradar.sources.base import (
    QueryOutcome,
    SourceBlocked,
    describe_error,
    is_blocked_status,
    looks_like_challenge,
    run_with_backoff,
    throttle,
)

ARBEITNOW_COUNTRIES = frozenset({"DE"})

_LOCATION_COUNTRIES = (
    (("netherlands", "nederland", "amsterdam", "rotterdam", "utrecht", "eindhoven", "den haag", "the hague"), "NL"),
    (("sweden", "sverige", "stockholm", "gothenburg", "göteborg", "malmö", "malmo"), "SE"),
    (("estonia", "eesti", "tallinn", "tartu"), "EE"),
    (("poland", "polska", "warsaw", "warszawa", "krakow", "kraków", "wroclaw", "wrocław", "gdansk", "gdańsk"), "PL"),
)
_OTHER_COUNTRIES = (
    "united kingdom", "london", "united states", "usa", "canada", "france", "paris",
    "spain", "madrid", "barcelona", "italy", "switzerland", "zurich", "zürich", "austria", "vienna",
)


def _infer_country(location: str | None) -> str | None:
    """Arbeitnow is Germany-focused; map explicit target-country mentions and drop obvious non-target ones."""
    text = (location or "").strip()
    folded = text.casefold()
    if not folded:
        return "DE"
    for markers, code in _LOCATION_COUNTRIES:
        if any(marker in folded for marker in markers):
            return code
    if any(marker in folded for marker in _OTHER_COUNTRIES):
        return None
    return "DE"


def _city_from_location(location: str | None) -> str | None:
    if not location:
        return None
    first = location.split(",", 1)[0].strip()
    if first.casefold() in {"germany", "deutschland", "remote", "europe"}:
        return None
    return first or None


def _iso_epoch(value: Any) -> str | None:
    if value is None or value == "":
        return None
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError):
        return None


def item_to_raw(item: dict[str, Any], active_countries: set[str]) -> RawJob | None:
    slug = str(item.get("slug") or "").strip()
    title = str(item.get("title") or "").strip()
    url = str(item.get("url") or "").strip()
    if not slug or not title or not url:
        return None
    folded = title.casefold()
    if TITLE_EXCLUDED_PATTERN.search(folded) or title_family(folded) == "none":
        return None
    location = str(item.get("location") or "").strip() or None
    country = _infer_country(location)
    if country is None or country not in active_countries:
        return None
    raw_desc = str(item.get("description") or "").strip()
    description = BeautifulSoup(raw_desc, "lxml").get_text("\n", strip=True) if raw_desc else None
    remote = bool(item.get("remote"))
    job_types = [str(v).strip() for v in (item.get("job_types") or []) if str(v).strip()]
    tags = ["arbeitnow.com"] + [str(t).strip() for t in (item.get("tags") or []) if str(t).strip()][:6]
    if remote:
        tags.append("remote")
    return RawJob(
        source="arbeitnow",
        source_id=slug,
        url=url,
        title=title,
        company=str(item.get("company_name") or "").strip() or None,
        city=_city_from_location(location),
        country=country,
        location_raw=location,
        work_mode_raw="remote" if remote else None,
        contract_raw=", ".join(job_types) or None,
        posted_at=_iso_epoch(item.get("created_at")),
        description=description or None,
        tags=tags,
        raw={"slug": slug, "remote": remote, "job_types": job_types, "location": location},
    )


def collect_arbeitnow(
    queries: list[str],
    config: AppConfig,
    *,
    limit: int | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    stop_flag: Callable[[], bool] | None = None,
    client: httpx.Client | None = None,
) -> list[QueryOutcome]:
    """Fetch recent pages from Arbeitnow and keep relevant roles in active countries."""
    settings = config.sources.arbeitnow
    query_label = queries[0] if queries else "DE:arbeitnow"
    requested_country, _ = parse_country_query(query_label, "DE")
    active = set(config.locations.active_countries) | {requested_country}
    cutoff_days = max(config.run.keep_jobs_days, 14) if config.run.keep_jobs_days > 0 else 30
    cutoff_ts = (datetime.now(timezone.utc) - timedelta(days=cutoff_days)).timestamp()

    owns_client = client is None
    http = client or httpx.Client(
        headers={"User-Agent": config.run.user_agent, "Accept": "application/json"},
        timeout=30.0,
        follow_redirects=True,
    )
    started = int(time.monotonic() * 1000)
    jobs: list[RawJob] = []
    seen_slugs: set[str] = set()
    try:
        for page in range(1, max(1, settings.max_pages) + 1):
            if stop_flag and stop_flag():
                return [QueryOutcome(query=query_label, jobs=jobs, status="skipped", error="stopped", duration_ms=int(time.monotonic() * 1000) - started)]
            if page > 1:
                throttle(settings.delay_seconds, sleeper=sleeper)
            url = f"{settings.endpoint}?page={page}" if "?" not in settings.endpoint else f"{settings.endpoint}&page={page}"

            def _fetch(target=url):
                resp = http.get(target)
                if is_blocked_status(resp.status_code) or looks_like_challenge(resp.text):
                    raise SourceBlocked(f"HTTP {resp.status_code} from arbeitnow.com")
                resp.raise_for_status()
                return resp.json()

            payload = run_with_backoff(_fetch, sleeper=sleeper)
            items = payload.get("data") or []
            if not items:
                break
            oldest_ts = None
            for item in items:
                if not isinstance(item, dict):
                    continue
                created = item.get("created_at")
                if isinstance(created, (int, float)):
                    oldest_ts = created if oldest_ts is None else min(oldest_ts, created)
                slug = str(item.get("slug") or "").strip()
                if not slug or slug in seen_slugs:
                    continue
                seen_slugs.add(slug)
                job = item_to_raw(item, active)
                if job is not None:
                    jobs.append(job)
                    if limit and len(jobs) >= limit:
                        return [QueryOutcome(query=query_label, jobs=jobs, status="ok", duration_ms=int(time.monotonic() * 1000) - started)]
            if not (payload.get("links") or {}).get("next"):
                break
            if oldest_ts is not None and oldest_ts < cutoff_ts:
                break
        return [QueryOutcome(query=query_label, jobs=jobs, status="ok", duration_ms=int(time.monotonic() * 1000) - started)]
    except SourceBlocked as exc:
        return [QueryOutcome(query=query_label, jobs=jobs, status="blocked", error=str(exc)[:300], duration_ms=int(time.monotonic() * 1000) - started)]
    except Exception as exc:
        return [QueryOutcome(query=query_label, jobs=jobs, status="error", error=describe_error(exc)[:300], duration_ms=int(time.monotonic() * 1000) - started)]
    finally:
        if owns_client:
            http.close()
