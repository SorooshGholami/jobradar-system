"""Estonia CV.ee collector (Estonia's largest job board, open robots.txt).

Lists active INFORMATION_TECHNOLOGY vacancies from CV.ee's public search API:
  GET https://cv.ee/api/v1/vacancy-search-service/search?categories[]=INFORMATION_TECHNOLOGY&limit=...

For unseen relevant roles (not senior/excluded and matching a target role family), fetches the
vacancy page HTML and reads structured sections from embedded __NEXT_DATA__.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

import httpx
from bs4 import BeautifulSoup

from jobradar.config import AppConfig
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

CVEE_COUNTRIES = frozenset({"EE"})
_ESTONIA_COUNTRY_ID = 1
_REMOTE_MAP = {
    "ON_SITE": "onsite",
    "ONSITE": "onsite",
    "HYBRID": "hybrid",
    "FLEXIBLE": "hybrid",
    "REMOTE": "remote",
    "FULLY_REMOTE": "remote",
}


def _town_lookup(locations: Any) -> dict[str, str]:
    """Build townId -> town name from CV.ee's __NEXT_DATA__ locations payload."""
    towns = (locations or {}).get("towns") if isinstance(locations, dict) else None
    mapping: dict[str, str] = {}
    if isinstance(towns, dict):
        for key, value in towns.items():
            if isinstance(value, str) and value.strip():
                mapping[str(key)] = value.strip()
            elif isinstance(value, dict):
                name = value.get("name") or value.get("en") or value.get("et")
                if name:
                    mapping[str(value.get("id") or key)] = str(name).strip()
    elif isinstance(towns, list):
        for item in towns:
            if isinstance(item, dict) and item.get("id") is not None:
                name = item.get("name") or item.get("en") or item.get("et")
                if name:
                    mapping[str(item["id"])] = str(name).strip()
    return mapping


def parse_vacancy_detail(html_text: str, vacancy_id: str) -> tuple[str | None, dict[str, str]]:
    """Extract (plain description text, town_id->name lookup) from a CV.ee vacancy page."""
    soup = BeautifulSoup(html_text or "", "lxml")
    script = soup.find("script", id="__NEXT_DATA__")
    if not script or not script.string:
        return None, {}
    try:
        data = json.loads(script.string)
    except json.JSONDecodeError:
        return None, {}
    page_props = (data.get("props") or {}).get("pageProps") or {}
    towns = _town_lookup(page_props.get("locations"))
    vac_map = page_props.get("vacancy") or {}
    vac = vac_map.get(str(vacancy_id)) if isinstance(vac_map, dict) else None
    if not isinstance(vac, dict):
        return None, towns
    sections: list[str] = []
    std = (vac.get("details") or {}).get("standardDetails") or []
    for block in std:
        if not isinstance(block, dict):
            continue
        heading = str(block.get("title") or "").strip()
        raw_html = str(block.get("content") or "").strip()
        body = BeautifulSoup(raw_html, "lxml").get_text("\n", strip=True) if raw_html else ""
        if heading and body:
            sections.append(f"{heading}\n{body}")
        elif body:
            sections.append(body)
    highlights = vac.get("highlights") or {}
    if isinstance(highlights, dict):
        benefits = highlights.get("additionalBenefits")
        if isinstance(benefits, str) and benefits.strip():
            sections.append(BeautifulSoup(benefits, "lxml").get_text("\n", strip=True))
    if not sections:
        # Image/PDF banner ads on cv.ee carry no standardDetails; keep their tagged keywords/skills.
        kw_objs = (vac.get("settings") or {}).get("keywords") or []
        kw_vals = [str(k.get("value") if isinstance(k, dict) else k).strip() for k in kw_objs]
        skill_vals = [str(s.get("name") if isinstance(s, dict) else s).strip() for s in (vac.get("skills") or [])]
        merged = [v for v in dict.fromkeys([*skill_vals, *kw_vals]) if v]
        if merged:
            sections.append("Keywords: " + ", ".join(merged))
    return ("\n\n".join(sections).strip() or None), towns


def _float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        num = float(value)
        return num if num > 0 else None
    except (TypeError, ValueError):
        return None


def vacancy_to_raw(
    summary: dict[str, Any],
    description: str | None,
    towns: dict[str, str],
    site_url: str,
) -> RawJob | None:
    vid = str(summary.get("id") or "").strip()
    title = str(summary.get("positionTitle") or "").strip()
    if not vid or not title:
        return None
    country_id = summary.get("countryId")
    if country_id is not None and country_id != _ESTONIA_COUNTRY_ID:
        return None
    folded = title.casefold()
    if TITLE_EXCLUDED_PATTERN.search(folded) or title_family(folded) == "none":
        return None

    town_id = summary.get("townId")
    city = towns.get(str(town_id)) if town_id is not None else None
    remote_raw = str(summary.get("remoteWorkType") or "").strip().upper()
    work_mode = _REMOTE_MAP.get(remote_raw)
    if work_mode is None and summary.get("remoteWork"):
        work_mode = "remote"
    sal_min = _float(summary.get("salaryFrom"))
    sal_max = _float(summary.get("salaryTo"))
    has_sal = sal_min is not None or sal_max is not None
    period = "hour" if (has_sal and summary.get("hourlySalary")) else ("month" if has_sal else None)

    fallback_parts: list[str] = []
    if not description:
        pos_content = str(summary.get("positionContent") or "").strip()
        if pos_content:
            fallback_parts.append(pos_content)
        kws = [str(k).strip() for k in (summary.get("keywords") or []) if str(k).strip()]
        skills = [str(s).strip() for s in (summary.get("skills") or []) if str(s).strip()]
        if kws or skills:
            fallback_parts.append("Skills: " + ", ".join(dict.fromkeys([*skills, *kws])))
    full_desc = description or ("\n\n".join(fallback_parts) or None)

    tags = ["cv.ee"]
    for lang in summary.get("languages") or []:
        if isinstance(lang, str) and lang.strip():
            tags.append(lang.strip())

    return RawJob(
        source="cvee",
        source_id=vid,
        url=f"{site_url.rstrip('/')}/en/vacancy/{vid}",
        title=title,
        company=str(summary.get("employerName") or "").strip() or None,
        city=city,
        country="EE",
        location_raw=f"{city}, Estonia" if city else "Estonia",
        work_mode_raw=work_mode,
        contract_raw=", ".join(str(w) for w in (summary.get("workTimes") or []) if w) or None,
        salary_min=sal_min,
        salary_max=sal_max,
        salary_currency="EUR" if has_sal else None,
        salary_period=period,
        posted_at=str(summary.get("publishDate") or "").strip() or None,
        description=full_desc,
        tags=tags,
        raw={
            "id": vid,
            "townId": town_id,
            "remoteWorkType": remote_raw or None,
            "expires_at": summary.get("expirationDate"),
        },
    )


def collect_cvee(
    queries: list[str],
    config: AppConfig,
    *,
    known_ids: set[str] | None = None,
    limit: int | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    stop_flag: Callable[[], bool] | None = None,
    client: httpx.Client | None = None,
) -> list[QueryOutcome]:
    """Fetch Estonia IT vacancies from CV.ee and retrieve descriptions for unseen relevant roles."""
    settings = config.sources.cvee
    query_label = queries[0] if queries else "EE:cv.ee"
    known = set(known_ids or ())
    wanted = settings.limit
    page_size = min(100, wanted)

    owns_client = client is None
    http = client or httpx.Client(
        headers={"User-Agent": config.run.user_agent, "Accept": "application/json, text/html, */*"},
        timeout=25.0,
        follow_redirects=True,
    )
    started = int(time.monotonic() * 1000)
    summaries: list[dict[str, Any]] = []
    try:
        offset = 0
        while len(summaries) < wanted:
            if stop_flag and stop_flag():
                return [QueryOutcome(query=query_label, status="skipped", error="stopped", duration_ms=int(time.monotonic() * 1000) - started)]
            if offset > 0:
                throttle(settings.delay_seconds, sleeper=sleeper)

            def _search(off=offset):
                resp = http.get(
                    settings.endpoint,
                    params={
                        "limit": min(page_size, wanted - len(summaries)),
                        "offset": off,
                        "categories[]": "INFORMATION_TECHNOLOGY",
                        "sorting": "LATEST",
                    },
                )
                if is_blocked_status(resp.status_code) or looks_like_challenge(resp.text):
                    raise SourceBlocked(f"HTTP {resp.status_code} from cv.ee")
                resp.raise_for_status()
                return resp.json()

            payload = run_with_backoff(_search, sleeper=sleeper)
            page = payload.get("vacancies") or []
            if not page:
                break
            summaries.extend(item for item in page if isinstance(item, dict))
            offset += len(page)
            total = payload.get("total")
            if len(page) < page_size or (isinstance(total, int) and offset >= total):
                break

        # Keep only relevant Estonian IT titles before fetching detail pages.
        relevant: list[dict[str, Any]] = []
        for item in summaries:
            cid = item.get("countryId")
            if cid is not None and cid != _ESTONIA_COUNTRY_ID:
                continue
            title = str(item.get("positionTitle") or "").strip().casefold()
            if not title or TITLE_EXCLUDED_PATTERN.search(title) or title_family(title) == "none":
                continue
            relevant.append(item)

        relevant = relevant[:limit] if limit else relevant
        towns: dict[str, str] = {}
        details: dict[str, str | None] = {}
        fetched_count = 0
        for item in relevant:
            vid = str(item.get("id") or "").strip()
            if not vid or vid in known or fetched_count >= settings.max_details_per_run:
                continue
            if stop_flag and stop_flag():
                break
            if fetched_count > 0:
                throttle(settings.delay_seconds, sleeper=sleeper)
            try:
                resp = http.get(f"{settings.site_url.rstrip('/')}/en/vacancy/{vid}")
                if is_blocked_status(resp.status_code) or looks_like_challenge(resp.text):
                    break
                if resp.status_code == 200:
                    desc, found_towns = parse_vacancy_detail(resp.text, vid)
                    details[vid] = desc
                    if found_towns:
                        towns.update(found_towns)
            except Exception:
                details[vid] = None
            fetched_count += 1

        jobs: list[RawJob] = []
        for item in relevant:
            vid = str(item.get("id") or "").strip()
            job = vacancy_to_raw(item, details.get(vid), towns, settings.site_url)
            if job is not None:
                jobs.append(job)
        return [QueryOutcome(query=query_label, jobs=jobs, status="ok", duration_ms=int(time.monotonic() * 1000) - started)]
    except SourceBlocked as exc:
        return [QueryOutcome(query=query_label, status="blocked", error=str(exc)[:300], duration_ms=int(time.monotonic() * 1000) - started)]
    except Exception as exc:
        return [QueryOutcome(query=query_label, status="error", error=describe_error(exc)[:300], duration_ms=int(time.monotonic() * 1000) - started)]
    finally:
        if owns_client:
            http.close()
