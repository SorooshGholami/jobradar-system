"""E-Estekhdam.com (IR) collector.

Uses the public JSON search API (`POST /search-api/search?page=N`) filtered to IT / network /
server / security / support / software positions, then fetches full job details via
`GET /search-api/jobs/k{uuid}` for unseen listings up to `max_details_per_run`.
Respects robots.txt (no disallowed `?posted=` or `?sort=` query parameters) and rate limits.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urljoin

import httpx

from jobradar.config import AppConfig, parse_country_query
from jobradar.models import RawJob
from jobradar.sources.base import (
    QueryOutcome,
    SourceBlocked,
    describe_error,
    is_blocked_status,
    run_with_backoff,
    throttle,
)

EESTEKHDAM_COUNTRIES = frozenset({"IR"})
_WS_RE = re.compile(r"\s+")
_CONTRACT_MAP = {
    "full": "تمام وقت",
    "part": "پاره وقت",
    "remote": "دورکاری",
    "intern": "کارآموزی",
    "project": "پروژه‌ای",
}


def _clean(text: str | None) -> str:
    return _WS_RE.sub(" ", (text or "").replace("\xa0", " ")).strip()


def format_detail_description(detail: dict[str, Any], summary_item: dict[str, Any]) -> str:
    """Assemble readable plain text from E-Estekhdam's structured job detail JSON."""
    parts: list[str] = []
    title = _clean(detail.get("title") or summary_item.get("title"))
    if title:
        parts.append(title)
    salary = _clean(str(detail.get("salary") or summary_item.get("salary") or ""))
    if salary:
        parts.append(f"حقوق: {salary}")
    positions = summary_item.get("positions") or []
    if positions:
        parts.append("عناوین شغلی: " + "، ".join(_clean(str(p)) for p in positions if _clean(str(p))))
    techs = summary_item.get("technologies") or detail.get("technologies") or []
    if techs:
        parts.append("مهارت‌ها: " + "، ".join(_clean(str(t)) for t in techs if _clean(str(t))))
    for sec in detail.get("qualificationParts") or []:
        if not isinstance(sec, dict):
            continue
        heading = _clean(sec.get("title"))
        body = (sec.get("text") or "").strip()
        if heading and body:
            parts.append(f"{heading}:\n{body}")
        elif body:
            parts.append(body)
    for other in detail.get("otherqualifications") or []:
        txt = _clean(str(other))
        if txt:
            parts.append(txt)
    return "\n\n".join(parts)[:12000]


def item_to_raw(item: dict[str, Any], detail: dict[str, Any] | None, base_url: str) -> RawJob | None:
    if item.get("expired"):
        return None
    uuid = str(item.get("uuid") or "").strip()
    jid = str(item.get("id") or "").strip()
    source_id = uuid or jid
    if not source_id:
        return None
    det = detail or {}
    title = _clean(det.get("title") or item.get("title") or item.get("short_title"))
    if not title:
        return None
    rel_url = str(det.get("url") or item.get("url") or f"/k{uuid}")
    url = urljoin(base_url.rstrip("/") + "/", rel_url.lstrip("/") if not rel_url.startswith("/") else rel_url)

    employer = det.get("employer") if isinstance(det.get("employer"), dict) else {}
    company = _clean(employer.get("name") or item.get("brand_name")) or None

    provinces = item.get("provinces") or []
    city = _clean(det.get("city") or det.get("province") or (provinces[0] if provinces else "")) or None
    loc_obj = det.get("location")
    loc_raw = _clean(loc_obj.get("text") if isinstance(loc_obj, dict) else str(loc_obj or item.get("location") or "")) or city or "ایران"

    contracts = det.get("contract") or item.get("contract") or []
    contract_labels = [_CONTRACT_MAP.get(str(c).lower(), str(c)) for c in contracts if str(c).strip()]
    contract_raw = "، ".join(dict.fromkeys(contract_labels)) or None

    description = format_detail_description(det, item)
    work_mode = "remote" if (
        any(str(c).lower() == "remote" or "دورکاری" in str(c) for c in contracts)
        or "دورکاری" in title
        or "دورکاری" in description[:400]
    ) else None

    posted_raw = str(det.get("date") or "").strip()
    posted_at = f"{posted_raw}T00:00:00+00:00" if len(posted_raw) == 10 and posted_raw[4] == "-" else (posted_raw or None)
    expires_at = str(det.get("validThrough") or "").strip()[:10] or None

    tags = [
        _clean(str(t))
        for t in [*(item.get("positions") or []), *(item.get("technologies") or [])]
        if _clean(str(t))
    ][:12]

    return RawJob(
        source="eestekhdam",
        source_id=source_id,
        url=url,
        title=title,
        company=company,
        city=city,
        country="IR",
        location_raw=loc_raw,
        work_mode_raw=work_mode,
        contract_raw=contract_raw,
        posted_at=posted_at,
        description=description or title,
        tags=tags,
        raw={
            "id": jid,
            "uuid": uuid,
            "expires_at": expires_at,
            "salary_raw": det.get("salary") or item.get("salary"),
            "provinces": provinces,
        },
    )


def collect_eestekhdam(
    queries: list[str],
    config: AppConfig,
    *,
    client: httpx.Client | None = None,
    known_ids: set[str] | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    stop_flag: Callable[[], bool] | None = None,
) -> list[QueryOutcome]:
    """Collect Iranian IT/network/software/support jobs from e-estekhdam.com JSON API."""
    cfg = config.sources.eestekhdam
    base_url = cfg.base_url.rstrip("/")
    own = client is None
    http = client or httpx.Client(
        headers={
            "User-Agent": config.run.user_agent,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Requested-With": "XMLHttpRequest",
            "x-lang": "fa",
        },
        timeout=25.0,
        follow_redirects=True,
    )
    known = known_ids or set()
    seen_ids: set[str] = set()
    outcomes: list[QueryOutcome] = []
    details_fetched = 0
    made_request = False
    blocked = False

    def _post_search(page: int, positions: list[str]) -> list[dict[str, Any]]:
        nonlocal made_request
        if made_request and cfg.delay_seconds > 0:
            throttle(cfg.delay_seconds, sleeper=sleeper)
        made_request = True
        resp = http.post(f"{base_url}/search-api/search", params={"page": page}, json={"position": positions})
        if is_blocked_status(resp.status_code):
            raise SourceBlocked(f"E-Estekhdam returned HTTP {resp.status_code}")
        resp.raise_for_status()
        body = resp.json()
        data = body.get("data") if isinstance(body, dict) else []
        return [item for item in (data or []) if isinstance(item, dict)]

    def _get_detail(uuid: str) -> dict[str, Any]:
        nonlocal made_request
        if made_request and cfg.delay_seconds > 0:
            throttle(cfg.delay_seconds, sleeper=sleeper)
        made_request = True
        resp = http.get(f"{base_url}/search-api/jobs/k{uuid}")
        if is_blocked_status(resp.status_code):
            raise SourceBlocked(f"E-Estekhdam detail returned HTTP {resp.status_code}")
        resp.raise_for_status()
        body = resp.json()
        return body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else {}

    try:
        for query in queries:
            if stop_flag and stop_flag():
                outcomes.append(QueryOutcome(query=query, status="stopped"))
                break
            if blocked:
                outcomes.append(QueryOutcome(query=query, status="skipped", error="source blocked"))
                continue
            _cc, _label = parse_country_query(query, config.locations.country)
            positions = list(cfg.positions)
            if not positions:
                outcomes.append(QueryOutcome(query=query, status="skipped", error="no positions configured"))
                continue
            started = time.monotonic()
            query_jobs: list[RawJob] = []
            try:
                for page in range(1, max(1, cfg.max_pages) + 1):
                    if stop_flag and stop_flag():
                        break
                    items = run_with_backoff(lambda p=page, pos=positions: _post_search(p, pos), sleeper=sleeper)
                    if not items:
                        break
                    for item in items:
                        if item.get("expired"):
                            continue
                        sid = str(item.get("uuid") or item.get("id") or "").strip()
                        if not sid or sid in seen_ids:
                            continue
                        seen_ids.add(sid)
                        detail = None
                        uuid = str(item.get("uuid") or "").strip()
                        if uuid and sid not in known and details_fetched < cfg.max_details_per_run:
                            try:
                                detail = run_with_backoff(lambda u=uuid: _get_detail(u), sleeper=sleeper)
                                details_fetched += 1
                            except SourceBlocked:
                                blocked = True
                                break
                            except Exception:
                                detail = None
                        raw = item_to_raw(item, detail, base_url)
                        if raw is not None:
                            query_jobs.append(raw)
                    if blocked or len(items) < 20:
                        break
                outcomes.append(
                    QueryOutcome(
                        query=query,
                        jobs=query_jobs,
                        status="blocked" if blocked else "ok",
                        duration_ms=int((time.monotonic() - started) * 1000),
                        error="E-Estekhdam blocked detail fetch" if blocked else None,
                    )
                )
            except SourceBlocked as exc:
                blocked = True
                outcomes.append(
                    QueryOutcome(
                        query=query,
                        jobs=query_jobs,
                        status="blocked",
                        duration_ms=int((time.monotonic() - started) * 1000),
                        error=str(exc),
                    )
                )
            except Exception as exc:
                outcomes.append(
                    QueryOutcome(
                        query=query,
                        jobs=query_jobs,
                        status="error",
                        duration_ms=int((time.monotonic() - started) * 1000),
                        error=describe_error(exc),
                    )
                )
    finally:
        if own:
            http.close()

    return outcomes
