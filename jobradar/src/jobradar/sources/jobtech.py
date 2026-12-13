"""Sweden Arbetsförmedlingen / Platsbanken JobTech Search API collector.

Official public open-data API (Creative Commons CC0, no API key required):
  GET https://jobsearch.api.jobtechdev.se/search?q=<query>&limit=<n>&published-after=<iso>

Returns full job descriptions, employer names, locations, and application deadlines directly
in search results (no per-job detail requests needed).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from jobradar.config import AppConfig, parse_country_query
from jobradar.models import RawJob
from jobradar.pipeline.rules import TITLE_EXCLUDED_PATTERN
from jobradar.sources.base import (
    QueryOutcome,
    SourceBlocked,
    describe_error,
    is_blocked_status,
    run_with_backoff,
    throttle,
)

JOBTECH_COUNTRIES = frozenset({"SE"})
_LOOKBACK_HOURS = 168  # 7 days: covers weekends / days off cleanly inside keep_jobs_days


def hit_to_raw(hit: dict[str, Any]) -> RawJob | None:
    ad_id = str(hit.get("id") or "").strip()
    title = str(hit.get("headline") or "").strip()
    if not ad_id or not title:
        return None
    if TITLE_EXCLUDED_PATTERN.search(title.casefold()):
        return None
    url = str(hit.get("webpage_url") or "").strip() or f"https://arbetsformedlingen.se/platsbanken/annonser/{ad_id}"
    employer = hit.get("employer") or {}
    company = str(employer.get("name") or employer.get("workplace") or "").strip() or None
    addr = hit.get("workplace_address") or {}
    city = str(addr.get("municipality") or addr.get("city") or "").strip() or None
    region = str(addr.get("region") or "").strip() or None
    location_raw = ", ".join(part for part in (city, region, "Sweden") if part)
    desc_obj = hit.get("description") or {}
    description = str(desc_obj.get("text") or "").strip() or None
    emp_type = (hit.get("employment_type") or {}).get("label")
    work_model = (hit.get("workplace_model") or {}).get("label") if isinstance(hit.get("workplace_model"), dict) else None
    occupation = (hit.get("occupation") or {}).get("label") if isinstance(hit.get("occupation"), dict) else None
    tags = ["platsbanken.se"]
    if occupation:
        tags.append(str(occupation))
    return RawJob(
        source="jobtech",
        source_id=ad_id,
        url=url,
        title=title,
        company=company,
        city=city,
        country="SE",
        location_raw=location_raw,
        work_mode_raw=str(work_model).strip() if work_model else None,
        contract_raw=str(emp_type).strip() if emp_type else None,
        posted_at=str(hit.get("publication_date") or "").strip() or None,
        description=description,
        tags=tags,
        raw={
            "id": ad_id,
            "expires_at": hit.get("application_deadline"),
            "occupation": occupation,
            "region": region,
        },
    )


def collect_jobtech(
    queries: list[str],
    config: AppConfig,
    *,
    limit: int | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    stop_flag: Callable[[], bool] | None = None,
    client: httpx.Client | None = None,
) -> list[QueryOutcome]:
    """Query Sweden's JobTech Search API for each configured English search term."""
    settings = config.sources.jobtech
    per_query = min(100, limit or settings.results_per_query)
    lookback = max(config.run.hours_old, _LOOKBACK_HOURS)
    published_after = (datetime.now(timezone.utc) - timedelta(hours=lookback)).strftime("%Y-%m-%dT%H:%M:%S")
    outcomes: list[QueryOutcome] = []
    owns_client = client is None
    http = client or httpx.Client(
        headers={"User-Agent": config.run.user_agent, "Accept": "application/json"},
        timeout=20.0,
        follow_redirects=True,
    )
    try:
        for index, query in enumerate(queries):
            if stop_flag and stop_flag():
                outcomes.append(QueryOutcome(query=query, status="skipped", error="stopped"))
                continue
            if index:
                throttle(settings.delay_seconds, sleeper=sleeper)
            _country, raw_query = parse_country_query(query, "SE")
            started = int(time.monotonic() * 1000)
            try:
                def _fetch(term=raw_query):
                    resp = http.get(
                        settings.endpoint,
                        params={"q": term, "limit": per_query, "published-after": published_after},
                    )
                    if is_blocked_status(resp.status_code):
                        raise SourceBlocked(f"HTTP {resp.status_code} from jobtechdev.se")
                    resp.raise_for_status()
                    return resp.json()

                payload = run_with_backoff(_fetch, sleeper=sleeper)
                hits = payload.get("hits") or []
                jobs = [job for hit in hits if isinstance(hit, dict) and (job := hit_to_raw(hit)) is not None]
                outcomes.append(
                    QueryOutcome(query=query, jobs=jobs, status="ok", duration_ms=int(time.monotonic() * 1000) - started)
                )
            except SourceBlocked as exc:
                outcomes.append(
                    QueryOutcome(query=query, status="blocked", error=str(exc)[:300], duration_ms=int(time.monotonic() * 1000) - started)
                )
                for remaining in queries[index + 1 :]:
                    outcomes.append(QueryOutcome(query=remaining, status="skipped", error="source blocked"))
                break
            except Exception as exc:
                outcomes.append(
                    QueryOutcome(query=query, status="error", error=describe_error(exc)[:300], duration_ms=int(time.monotonic() * 1000) - started)
                )
    finally:
        if owns_client:
            http.close()
    return outcomes
