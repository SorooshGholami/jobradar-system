"""EURES (European Commission) public REST search API collector (NL, DE, EE).

Official EU Public Employment Services aggregator (no API key, no cost):
  POST https://europa.eu/eures/api/jv-searchengine/public/jv-search/search

Covers Dutch werk.nl (NL), German Bundesagentur für Arbeit (DE), and Estonian Töötukassa (EE).
Sweden (SE) is already covered directly by JobTech / Platsbanken and Poland (PL) by Hexjobs.
Full descriptions are returned directly in search responses (no per-job detail requests).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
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
    run_with_backoff,
    throttle,
)

# NL (werk.nl), DE (Bundesagentur für Arbeit), EE (Töötukassa).
EURES_COUNTRIES = frozenset({"NL", "DE", "EE"})
_PORTAL_URL = "https://europa.eu/eures/portal/jv-se/jv-details"

# Common NUTS region prefixes -> readable city / metro labels when EURES gives only NUTS codes.
_NUTS_CITIES = {
    "NL32B": "Amsterdam",
    "NL329": "Amsterdam",
    "NL33C": "Rotterdam",
    "NL332": "Den Haag",
    "NL310": "Utrecht",
    "NL414": "Eindhoven",
    "DE300": "Berlin",
    "DE600": "Hamburg",
    "DE212": "München",
    "DEA23": "Köln",
    "DE712": "Frankfurt am Main",
    "DE111": "Stuttgart",
    "DEA11": "Düsseldorf",
    "DED51": "Leipzig",
    "DE501": "Bremen",
    "EE001": "Tallinn",
    "EE008": "Tartu",
}


def _iso_ms(value: Any) -> str | None:
    if value is None or value == "":
        return None
    try:
        ms = float(value)
        if ms <= 0:
            return None
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError):
        return None


def _city_from_location_map(location_map: Any, country: str) -> str | None:
    if not isinstance(location_map, dict):
        return None
    codes = location_map.get(country.upper()) or location_map.get(country.lower()) or []
    if not isinstance(codes, list):
        return None
    for code in codes:
        name = _NUTS_CITIES.get(str(code).upper())
        if name:
            return name
    return None


def jv_to_raw(item: dict[str, Any], country: str, cutoff_ms: float | None = None) -> RawJob | None:
    jid = str(item.get("id") or "").strip()
    title = str(item.get("title") or "").strip()
    if not jid or not title:
        return None
    folded = title.casefold()
    if TITLE_EXCLUDED_PATTERN.search(folded) or title_family(folded) == "none":
        return None
    stamp_ms = item.get("lastModificationDate") or item.get("creationDate")
    if cutoff_ms is not None and isinstance(stamp_ms, (int, float)) and stamp_ms < cutoff_ms:
        return None
    employer = item.get("employer") or {}
    company = str(employer.get("name") if isinstance(employer, dict) else employer or "").strip() or None
    city = _city_from_location_map(item.get("locationMap"), country)
    schedules = [str(s).strip() for s in (item.get("positionScheduleCodes") or []) if str(s).strip()]
    langs = [str(lang).strip() for lang in (item.get("availableLanguages") or []) if str(lang).strip()]
    tags = ["eures.europa.eu", *langs[:3]]
    return RawJob(
        source="eures",
        source_id=jid,
        url=f"{_PORTAL_URL}/{jid}",
        title=title,
        company=company,
        city=city,
        country=country.upper(),
        location_raw=f"{city}, {country.upper()}" if city else country.upper(),
        contract_raw=", ".join(schedules) or None,
        posted_at=_iso_ms(item.get("creationDate") or item.get("lastModificationDate")),
        description=str(item.get("description") or "").strip() or None,
        tags=tags,
        raw={
            "id": jid,
            "availableLanguages": langs,
            "locationMap": item.get("locationMap"),
            "positionOfferingCode": item.get("positionOfferingCode"),
        },
    )


def collect_eures(
    queries: list[str],
    config: AppConfig,
    *,
    limit: int | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    stop_flag: Callable[[], bool] | None = None,
    client: httpx.Client | None = None,
) -> list[QueryOutcome]:
    """Query the official EU EURES search API for configured countries (NL, DE, EE)."""
    settings = config.sources.eures
    per_query = min(50, limit or settings.results_per_query)
    cutoff_days = max(config.run.keep_jobs_days, 14) if config.run.keep_jobs_days > 0 else 30
    cutoff_ms = (datetime.now(timezone.utc) - timedelta(days=cutoff_days)).timestamp() * 1000.0

    outcomes: list[QueryOutcome] = []
    owns_client = client is None
    http = client or httpx.Client(
        headers={
            "User-Agent": config.run.user_agent,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        timeout=25.0,
        follow_redirects=True,
    )
    try:
        for index, query in enumerate(queries):
            if stop_flag and stop_flag():
                outcomes.append(QueryOutcome(query=query, status="skipped", error="stopped"))
                continue
            country, raw_query = parse_country_query(query, config.locations.country)
            if country not in EURES_COUNTRIES:
                outcomes.append(QueryOutcome(query=query, status="ok"))
                continue
            if index:
                throttle(settings.delay_seconds, sleeper=sleeper)
            started = int(time.monotonic() * 1000)
            body = {
                "keywords": [{"keyword": raw_query, "specificSearchCode": "EVERYWHERE"}],
                "locationCodes": [country.lower()],
                "pagination": {"page": 1, "resultsPerPage": per_query},
                "sorting": {"sortBy": "MOST_RECENT"},
            }
            try:
                def _fetch(payload=body):
                    resp = http.post(settings.endpoint, json=payload)
                    if is_blocked_status(resp.status_code):
                        raise SourceBlocked(f"HTTP {resp.status_code} from europa.eu/eures")
                    resp.raise_for_status()
                    return resp.json()

                data = run_with_backoff(_fetch, sleeper=sleeper)
                jvs = data.get("jvs") or []
                jobs = [job for item in jvs if isinstance(item, dict) and (job := jv_to_raw(item, country, cutoff_ms)) is not None]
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
