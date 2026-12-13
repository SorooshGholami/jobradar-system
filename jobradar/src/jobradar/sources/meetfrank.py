"""MeetFrank public AI Jobs API collector (EE, NL, DE, SE, PL).

Endpoint: https://api.meetfrank.com/ai/jobs?country=<CC>&page=<p>&limit=<n>
Official public JSON API returning full Markdown descriptions, salaries, remote mode,
and seniorities with no per-job detail requests needed.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx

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

MEETFRANK_COUNTRIES = frozenset({"EE", "NL", "DE", "SE", "PL"})
_SENIOR_ONLY = {"senior", "lead", "executive", "principal", "director", "c-level"}
_REMOTE_MAP = {"ONSITE": "onsite", "HYBRID": "hybrid", "REMOTE": "remote"}
_PERIOD_MAP = {"year": "year", "annual": "year", "month": "month", "hour": "hour"}


def _float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        num = float(value)
        return num if num > 0 else None
    except (TypeError, ValueError):
        return None


def _is_senior_only(seniorities: list[Any]) -> bool:
    cleaned = [str(s).strip().casefold() for s in seniorities if str(s).strip()]
    return bool(cleaned) and all(level in _SENIOR_ONLY for level in cleaned)


def item_to_raw(item: dict[str, Any], country: str) -> RawJob | None:
    job_id = str(item.get("id") or "").strip()
    title = str(item.get("title") or "").strip()
    if not job_id or not title:
        return None
    if _is_senior_only(item.get("seniorities") or []):
        return None
    folded = title.casefold()
    if TITLE_EXCLUDED_PATTERN.search(folded) or title_family(folded) == "none":
        return None

    url = str(item.get("applyUrl") or "").strip() or f"https://meetfrank.com/jobs/{job_id}"
    location = str(item.get("location") or "").strip() or None
    city = location.split(",", 1)[0].strip() if location else None
    remote_obj = item.get("remote") or {}
    remote_type = str(remote_obj.get("type") or "").strip().upper() if isinstance(remote_obj, dict) else ""
    work_mode = _REMOTE_MAP.get(remote_type)

    salary = item.get("salary") or {}
    sal_min = _float(salary.get("min")) if isinstance(salary, dict) else None
    sal_max = _float(salary.get("max")) if isinstance(salary, dict) else None
    sal_cur = str(salary.get("currency") or "").strip() or None if isinstance(salary, dict) else None
    sal_per = _PERIOD_MAP.get(str(salary.get("period") or "").strip().casefold()) if isinstance(salary, dict) else None

    description = str(item.get("description") or "").strip()
    if not description and isinstance(item.get("snippets"), list):
        description = "\n".join(str(s).strip() for s in item["snippets"] if str(s).strip())

    tags = ["meetfrank.com"]
    for s in item.get("seniorities") or []:
        if str(s).strip():
            tags.append(str(s).strip())
    for s in (item.get("skills") or [])[:5]:
        if str(s).strip():
            tags.append(str(s).strip())

    return RawJob(
        source="meetfrank",
        source_id=job_id,
        url=url,
        title=title,
        company=str(item.get("company") or "").strip() or None,
        city=city or None,
        country=country.upper(),
        location_raw=location or country.upper(),
        work_mode_raw=work_mode,
        contract_raw=str(item.get("employmentType") or "").strip() or None,
        salary_min=sal_min,
        salary_max=sal_max,
        salary_currency=sal_cur if (sal_min or sal_max) else None,
        salary_period=sal_per if (sal_min or sal_max) else None,
        posted_at=str(item.get("publishedAt") or "").strip() or None,
        description=description or None,
        tags=tags,
        raw={
            "id": job_id,
            "speciality": item.get("speciality"),
            "seniorities": item.get("seniorities"),
            "language": item.get("language"),
            "remote": remote_type or None,
        },
    )


def collect_meetfrank(
    queries: list[str],
    config: AppConfig,
    *,
    limit: int | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    stop_flag: Callable[[], bool] | None = None,
    client: httpx.Client | None = None,
) -> list[QueryOutcome]:
    """Fetch active jobs from MeetFrank for each active country."""
    settings = config.sources.meetfrank
    outcomes: list[QueryOutcome] = []
    owns_client = client is None
    http = client or httpx.Client(
        headers={"User-Agent": config.run.user_agent, "Accept": "application/json"},
        timeout=25.0,
        follow_redirects=True,
    )
    try:
        for index, query in enumerate(queries):
            if stop_flag and stop_flag():
                outcomes.append(QueryOutcome(query=query, status="skipped", error="stopped"))
                continue
            country, _label = parse_country_query(query, config.locations.country)
            if index:
                throttle(settings.delay_seconds, sleeper=sleeper)
            started = int(time.monotonic() * 1000)
            jobs: list[RawJob] = []
            seen: set[str] = set()
            try:
                for page in range(1, max(1, settings.max_pages_per_country) + 1):
                    if stop_flag and stop_flag():
                        break
                    if page > 1:
                        throttle(settings.delay_seconds, sleeper=sleeper)

                    def _fetch(cc=country, pg=page):
                        resp = http.get(
                            settings.endpoint,
                            params={"country": cc, "page": pg, "limit": settings.page_size},
                        )
                        if is_blocked_status(resp.status_code) or looks_like_challenge(resp.text):
                            raise SourceBlocked(f"HTTP {resp.status_code} from meetfrank.com")
                        resp.raise_for_status()
                        return resp.json()

                    payload = run_with_backoff(_fetch, sleeper=sleeper)
                    items = payload.get("jobs") or []
                    if not items:
                        break
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        jid = str(item.get("id") or "").strip()
                        if not jid or jid in seen:
                            continue
                        seen.add(jid)
                        job = item_to_raw(item, country)
                        if job is not None:
                            jobs.append(job)
                            if limit and len(jobs) >= limit:
                                break
                    if (limit and len(jobs) >= limit) or not payload.get("hasMore"):
                        break
                outcomes.append(
                    QueryOutcome(query=query, jobs=jobs, status="ok", duration_ms=int(time.monotonic() * 1000) - started)
                )
            except SourceBlocked as exc:
                outcomes.append(
                    QueryOutcome(query=query, jobs=jobs, status="blocked", error=str(exc)[:300], duration_ms=int(time.monotonic() * 1000) - started)
                )
                for remaining in queries[index + 1 :]:
                    outcomes.append(QueryOutcome(query=remaining, status="skipped", error="source blocked"))
                break
            except Exception as exc:
                outcomes.append(
                    QueryOutcome(query=query, jobs=jobs, status="error", error=describe_error(exc)[:300], duration_ms=int(time.monotonic() * 1000) - started)
                )
    finally:
        if owns_client:
            http.close()
    return outcomes
