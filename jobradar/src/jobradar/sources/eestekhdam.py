"""E-Estekhdam.com (IR) collector.

Uses the public JSON search API (`POST /search-api/search?page=N`) filtered to IT / network /
server / security / support / software positions, then fetches full job details via
`GET /search-api/jobs/k{uuid}` for unseen listings up to `max_details_per_run`.
Also parses the public nationwide government & bank exam calendar (`GET /استخدام`, open
registration table) when queried with `IR:e-estekhdam-gov`.
Respects robots.txt (no disallowed `?posted=` or `?sort=` query parameters) and rate limits.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qs, quote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from jobradar.config import AppConfig, parse_country_query
from jobradar.models import RawJob
from jobradar.sources.base import (
    QueryOutcome,
    SourceBlocked,
    describe_error,
    is_blocked_status,
    looks_like_challenge,
    run_with_backoff,
    throttle,
)
from jobradar.sources.iranestekhdam import _jalali_to_gregorian

EESTEKHDAM_COUNTRIES = frozenset({"IR"})
_WS_RE = re.compile(r"\s+")
_PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_JALALI_MONTHS = {
    "فروردین": 1,
    "اردیبهشت": 2,
    "خرداد": 3,
    "تیر": 4,
    "مرداد": 5,
    "شهریور": 6,
    "مهر": 7,
    "آبان": 8,
    "آذر": 9,
    "دی": 10,
    "بهمن": 11,
    "اسفند": 12,
}
_MONTH_PAT = "|".join(_JALALI_MONTHS)
_JALALI_RANGE_RE = re.compile(
    rf"(\d{{1,2}})\s*(?:({_MONTH_PAT})\s*)?(?:الی|تا|-|–)\s*(\d{{1,2}})\s*({_MONTH_PAT})\s*(1[34]\d{{2}})"
)
_JALALI_SINGLE_RE = re.compile(rf"(\d{{1,2}})\s*({_MONTH_PAT})\s*(1[34]\d{{2}})")
_PROVINCE_NAMES = (
    "تهران", "اصفهان", "فارس", "شیراز", "خراسان رضوی", "مشهد", "البرز", "کرج",
    "آذربایجان شرقی", "تبریز", "آذربایجان غربی", "ارومیه", "خوزستان", "اهواز",
    "گیلان", "رشت", "مازندران", "ساری", "کرمان", "کرمانشاه", "قم", "یزد",
    "مرکزی", "اراک", "قزوین", "همدان", "گلستان", "گرگان", "هرمزگان", "بندرعباس",
    "بوشهر", "سمنان", "زنجان", "اردبیل", "لرستان", "کردستان", "سیستان و بلوچستان",
    "چهارمحال", "کهگیلویه", "ایلام", "خراسان شمالی", "خراسان جنوبی", "کیش",
)
_CONTRACT_MAP = {
    "full": "تمام وقت",
    "part": "پاره وقت",
    "remote": "دورکاری",
    "intern": "کارآموزی",
    "project": "پروژه‌ای",
}


def _clean(text: str | None) -> str:
    return _WS_RE.sub(" ", (text or "").replace("\xa0", " ")).strip()


def _jalali_iso(jy: int, jm: int, jd: int) -> str | None:
    try:
        gy, gm, gd = _jalali_to_gregorian(jy, jm, jd)
        return datetime(gy, gm, gd, tzinfo=timezone.utc).isoformat(timespec="seconds")
    except ValueError:
        return None


def parse_gov_date_window(text: str | None) -> tuple[str | None, str | None]:
    """Parse Persian registration windows like '۲۴ الی ۲۸ آذر ۱۴۰۵' -> (start_iso, end_date)."""
    raw = _clean(text).translate(_PERSIAN_DIGITS)
    if not raw:
        return None, None
    m = _JALALI_RANGE_RE.search(raw)
    if m:
        d1, m1_name, d2, m2_name, year = int(m.group(1)), m.group(2), int(m.group(3)), m.group(4), int(m.group(5))
        m2 = _JALALI_MONTHS[m2_name]
        m1 = _JALALI_MONTHS[m1_name] if m1_name else m2
        start_iso = _jalali_iso(year, m1, d1)
        end_iso = _jalali_iso(year, m2, d2)
        return start_iso, (end_iso[:10] if end_iso else None)
    m = _JALALI_SINGLE_RE.search(raw)
    if m:
        start_iso = _jalali_iso(int(m.group(3)), _JALALI_MONTHS[m.group(2)], int(m.group(1)))
        return start_iso, None
    return None, None


def _detect_province(text: str) -> str:
    for name in _PROVINCE_NAMES:
        if name in text:
            return name
    return "سراسری"


def parse_gov_calendar(html_text: str, base_url: str) -> list[dict[str, Any]]:
    """Parse currently-open government & bank registrations from e-estekhdam.com/استخدام."""
    soup = BeautifulSoup(html_text or "", "lxml")
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for table in soup.select("table"):
        # Only take the active registration table ('ثبت نام'), skipping closed/results tables.
        label = ""
        for prev in table.find_all_previous(["div", "p", "h2", "h3", "h4", "li", "button"], limit=6):
            tx = _clean(prev.get_text(" ", strip=True))
            if tx and len(tx) < 80:
                label = tx
                break
        if label != "ثبت نام":
            continue
        rows = table.select("tbody tr") or table.select("tr")
        for tr in rows:
            tds = tr.select("td")
            if not tds:
                continue
            anchor = tds[0].select_one("a[href]")
            if anchor is None:
                continue
            org = _clean(anchor.get_text(" ", strip=True))
            href = (anchor.get("href") or "").strip()
            if not org or not href:
                continue
            url = urljoin(base_url.rstrip("/") + "/", href)
            parsed = urlparse(url)
            post_id = (parse_qs(parsed.query).get("p") or [""])[0].strip()
            sid = f"gov-{post_id}" if post_id else "gov-" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:14]
            if sid in seen:
                continue
            seen.add(sid)
            reg_window = _clean(tds[1].get_text(" ", strip=True)) if len(tds) > 1 else ""
            card_date = _clean(tds[2].get_text(" ", strip=True)) if len(tds) > 2 else ""
            exam_date = _clean(tds[3].get_text(" ", strip=True)) if len(tds) > 3 else ""
            posted_at, expires_at = parse_gov_date_window(reg_window)
            title = org if (org.startswith("استخدام") or org.startswith("آزمون")) else f"استخدام {org}"
            entries.append(
                {
                    "source_id": sid,
                    "url": url,
                    "title": title,
                    "company": org,
                    "city": _detect_province(org),
                    "reg_window": reg_window,
                    "card_date": card_date,
                    "exam_date": exam_date,
                    "posted_at": posted_at,
                    "expires_at": expires_at,
                }
            )
    return entries


def extract_gov_detail_description(html_text: str) -> str:
    """Extract clean text from an e-estekhdam.com government/bank exam page."""
    soup = BeautifulSoup(html_text or "", "lxml")
    for tag in soup.select("script, style, nav, footer, header, .comments, .related-posts"):
        tag.decompose()
    container = soup.select_one("article") or soup.select_one(".entry-content") or soup.select_one("main") or soup.body
    if container is None:
        return ""
    lines = [_clean(line) for line in container.get_text("\n").splitlines()]
    kept = [line for line in lines if line]
    return "\n".join(kept)[:12000]


def gov_entry_to_raw(entry: dict[str, Any], detail_text: str, *, is_known: bool = False) -> RawJob:
    tags = ["آزمون استخدامی", "استخدام دولتی"]
    if "بانک" in entry["title"]:
        tags.append("استخدام بانک")
    if is_known and not detail_text:
        description = ""
    else:
        meta_parts = [entry["title"]]
        if entry.get("reg_window"):
            meta_parts.append(f"مهلت ثبت نام: {entry['reg_window']}")
        if entry.get("exam_date"):
            meta_parts.append(f"زمان آزمون: {entry['exam_date']}")
        if detail_text:
            meta_parts.append(detail_text)
        description = "\n\n".join(meta_parts)[:12000]
    return RawJob(
        source="eestekhdam",
        source_id=entry["source_id"],
        url=entry["url"],
        title=entry["title"],
        company=entry["company"],
        city=entry["city"],
        country="IR",
        location_raw=entry["city"],
        work_mode_raw=None,
        contract_raw="در حال ثبت نام",
        posted_at=entry.get("posted_at"),
        description=description,
        tags=tags,
        raw={
            "gov_exam": True,
            "reg_window": entry.get("reg_window"),
            "exam_date": entry.get("exam_date"),
            "expires_at": entry.get("expires_at"),
        },
    )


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


def item_to_raw(item: dict[str, Any], detail: dict[str, Any] | None, base_url: str, *, is_known: bool = False) -> RawJob | None:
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

    # For already-known sightings whose detail endpoint was skipped, pass "" so db.upsert_job
    # preserves the stored full description instead of overwriting it with the short card summary.
    if is_known and detail is None:
        description = ""
    else:
        description = format_detail_description(det, item) or title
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
        description=description,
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

    def _get_html(url: str) -> str:
        nonlocal made_request
        if made_request and cfg.delay_seconds > 0:
            throttle(cfg.delay_seconds, sleeper=sleeper)
        made_request = True
        resp = http.get(url, headers={"Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8"})
        if is_blocked_status(resp.status_code):
            raise SourceBlocked(f"E-Estekhdam HTML returned HTTP {resp.status_code}")
        resp.raise_for_status()
        text = resp.text
        if looks_like_challenge(text):
            raise SourceBlocked("E-Estekhdam returned a bot challenge")
        return text

    try:
        for query in queries:
            if stop_flag and stop_flag():
                outcomes.append(QueryOutcome(query=query, status="stopped"))
                break
            if blocked:
                outcomes.append(QueryOutcome(query=query, status="skipped", error="source blocked"))
                continue
            _cc, label = parse_country_query(query, config.locations.country)
            started = time.monotonic()
            query_jobs: list[RawJob] = []
            try:
                if label == "e-estekhdam-gov":
                    cal_url = f"{base_url}/{quote('استخدام', safe='')}"
                    cal_html = run_with_backoff(lambda u=cal_url: _get_html(u), sleeper=sleeper)
                    entries = parse_gov_calendar(cal_html, base_url)
                    for entry in entries:
                        if stop_flag and stop_flag():
                            break
                        sid = entry["source_id"]
                        if sid in seen_ids:
                            continue
                        seen_ids.add(sid)
                        is_known = sid in known
                        detail_text = ""
                        if not is_known and details_fetched < cfg.max_details_per_run:
                            try:
                                det_html = run_with_backoff(lambda u=entry["url"]: _get_html(u), sleeper=sleeper)
                                detail_text = extract_gov_detail_description(det_html)
                                details_fetched += 1
                            except SourceBlocked:
                                blocked = True
                                break
                            except Exception:
                                detail_text = ""
                        query_jobs.append(gov_entry_to_raw(entry, detail_text, is_known=is_known))
                    outcomes.append(
                        QueryOutcome(
                            query=query,
                            jobs=query_jobs,
                            status="blocked" if blocked else "ok",
                            duration_ms=int((time.monotonic() - started) * 1000),
                            error="E-Estekhdam blocked gov detail fetch" if blocked else None,
                        )
                    )
                    continue

                positions = list(cfg.positions)
                if not positions:
                    outcomes.append(QueryOutcome(query=query, status="skipped", error="no positions configured"))
                    continue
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
                        is_known = sid in known
                        detail = None
                        uuid = str(item.get("uuid") or "").strip()
                        if uuid and not is_known and details_fetched < cfg.max_details_per_run:
                            try:
                                detail = run_with_backoff(lambda u=uuid: _get_detail(u), sleeper=sleeper)
                                details_fetched += 1
                            except SourceBlocked:
                                blocked = True
                                break
                            except Exception:
                                detail = None
                        raw = item_to_raw(item, detail, base_url, is_known=is_known)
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
