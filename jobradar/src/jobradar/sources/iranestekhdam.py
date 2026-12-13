"""IranEstekhdam.ir (IR) collector.

Fetches public IT / network / software / government / bank category pages from iranestekhdam.ir
(HTML cards in `li.search-post-item`) and retrieves full job descriptions for unseen listings up
to `max_details_per_run`. Respects robots.txt and rate limits.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin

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

IRANESTEKHDAM_COUNTRIES = frozenset({"IR"})

_PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_REL_DATE_RE = re.compile(r"(\d+)\s*(دقیقه|ساعت|روز|هفته|ماه)\s*پیش")
_WS_RE = re.compile(r"\s+")


def _clean(text: str | None) -> str:
    return _WS_RE.sub(" ", (text or "").replace("\xa0", " ")).strip()


def parse_persian_relative_date(text: str | None, *, now: datetime | None = None) -> str | None:
    """Convert Persian relative stamps like '۱۱ ساعت پیش' or '۲ روز پیش' to UTC ISO date."""
    raw = _clean(text).translate(_PERSIAN_DIGITS)
    if not raw:
        return None
    ref = now or datetime.now(timezone.utc)
    if "لحظاتی پیش" in raw or "امروز" in raw or "دقایقی پیش" in raw:
        return ref.isoformat(timespec="seconds")
    if "دیروز" in raw:
        return (ref - timedelta(days=1)).isoformat(timespec="seconds")
    match = _REL_DATE_RE.search(raw)
    if not match:
        return None
    amount = int(match.group(1))
    unit = match.group(2)
    delta = {
        "دقیقه": timedelta(minutes=amount),
        "ساعت": timedelta(hours=amount),
        "روز": timedelta(days=amount),
        "هفته": timedelta(weeks=amount),
        "ماه": timedelta(days=amount * 30),
    }[unit]
    return (ref - delta).isoformat(timespec="seconds")


def parse_category_cards(html_text: str, base_url: str, *, now: datetime | None = None) -> list[dict]:
    """Parse `li.search-post-item` job cards from an iranestekhdam.ir category page."""
    soup = BeautifulSoup(html_text or "", "lxml")
    cards: list[dict] = []
    seen: set[str] = set()
    for li in soup.select("li.search-post-item"):
        anchor = li.select_one("a[data-id]") or li.select_one("a.d-flex[href]") or li.select_one("a[href]")
        if anchor is None:
            continue
        href = (anchor.get("href") or "").strip()
        if not href or "/karjoo/" in href:
            continue
        url = urljoin(base_url.rstrip("/") + "/", href)
        data_id = (anchor.get("data-id") or "").strip()
        if not data_id:
            bm = li.select_one("[data-id]")
            data_id = (bm.get("data-id") or "").strip() if bm else ""
        if not data_id:
            data_id = href.rstrip("/").split("/")[-1][:64]
        if not data_id or data_id in seen:
            continue
        seen.add(data_id)

        title_el = li.select_one("strong.detail.title") or li.select_one(".title")
        title = _clean(title_el.get_text(" ", strip=True) if title_el else anchor.get_text(" ", strip=True))
        if not title:
            continue
        details = [_clean(sp.get_text(" ", strip=True)) for sp in li.select("span.detail") if _clean(sp.get_text(" ", strip=True))]
        company = details[0] if len(details) >= 1 else None
        city = details[1] if len(details) >= 2 else None
        contract_raw = details[2] if len(details) >= 3 else None
        date_el = li.select_one("span.date")
        date_raw = _clean(date_el.get_text(" ", strip=True)) if date_el else ""
        cards.append(
            {
                "source_id": data_id,
                "url": url,
                "title": title,
                "company": company,
                "city": city,
                "contract_raw": contract_raw,
                "posted_at": parse_persian_relative_date(date_raw, now=now),
                "date_raw": date_raw,
            }
        )
    return cards


def extract_detail_description(html_text: str) -> str:
    """Extract clean readable text from an iranestekhdam.ir job detail page."""
    soup = BeautifulSoup(html_text or "", "lxml")
    for tag in soup.select("script, style, nav, footer, header, .related-posts, .comments"):
        tag.decompose()
    container = (
        soup.select_one("article")
        or soup.select_one(".post-content")
        or soup.select_one("main")
        or soup.body
    )
    if container is None:
        return ""
    lines = [_clean(line) for line in container.get_text("\n").splitlines()]
    kept = [line for line in lines if line]
    return "\n".join(kept)[:12000]


def card_to_raw(card: dict, description: str, category: str) -> RawJob:
    city = card.get("city")
    work_mode = "remote" if ("دورکاری" in (city or "") or "دورکاری" in (card.get("title") or "") or "دورکاری" in (description or "")[:400]) else None
    return RawJob(
        source="iranestekhdam",
        source_id=str(card["source_id"]),
        url=str(card["url"]),
        title=str(card["title"]),
        company=card.get("company"),
        city=city,
        country="IR",
        location_raw=city or "ایران",
        work_mode_raw=work_mode,
        contract_raw=card.get("contract_raw"),
        posted_at=card.get("posted_at"),
        description=description or card.get("title") or "",
        tags=[category] if category else [],
        raw={"category": category, "date_raw": card.get("date_raw") or ""},
    )


def collect_iranestekhdam(
    queries: list[str],
    config: AppConfig,
    *,
    client: httpx.Client | None = None,
    known_ids: set[str] | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    stop_flag: Callable[[], bool] | None = None,
) -> list[QueryOutcome]:
    """Collect Iranian IT/network/software/government jobs from iranestekhdam.ir categories."""
    cfg = config.sources.iranestekhdam
    base_url = cfg.base_url.rstrip("/")
    own = client is None
    http = client or httpx.Client(
        headers={"User-Agent": config.run.user_agent, "Accept-Language": "fa-IR,fa;q=0.9,en;q=0.5"},
        timeout=25.0,
        follow_redirects=True,
    )
    known = known_ids or set()
    seen_ids: set[str] = set()
    outcomes: list[QueryOutcome] = []
    details_fetched = 0
    made_request = False
    blocked = False

    def _get(url: str) -> str:
        nonlocal made_request
        if made_request and cfg.delay_seconds > 0:
            throttle(cfg.delay_seconds, sleeper=sleeper)
        made_request = True
        resp = http.get(url)
        if is_blocked_status(resp.status_code):
            raise SourceBlocked(f"IranEstekhdam returned HTTP {resp.status_code}")
        resp.raise_for_status()
        text = resp.text
        if looks_like_challenge(text):
            raise SourceBlocked("IranEstekhdam returned a bot challenge")
        return text

    try:
        for query in queries:
            if stop_flag and stop_flag():
                outcomes.append(QueryOutcome(query=query, status="stopped"))
                break
            if blocked:
                outcomes.append(QueryOutcome(query=query, status="skipped", error="source blocked"))
                continue
            _cc, category = parse_country_query(query, config.locations.country)
            started = time.monotonic()
            query_jobs: list[RawJob] = []
            try:
                for page in range(1, max(1, cfg.max_pages_per_category) + 1):
                    if stop_flag and stop_flag():
                        break
                    cat_url = f"{base_url}/category/{quote(category, safe='')}/"
                    if page > 1:
                        cat_url += f"?page={page}"
                    html_text = run_with_backoff(lambda u=cat_url: _get(u), sleeper=sleeper)
                    cards = parse_category_cards(html_text, base_url)
                    if not cards:
                        break
                    new_on_page = 0
                    for card in cards:
                        sid = card["source_id"]
                        if sid in seen_ids:
                            continue
                        seen_ids.add(sid)
                        new_on_page += 1
                        desc = ""
                        if sid not in known and details_fetched < cfg.max_details_per_run:
                            try:
                                det_html = run_with_backoff(lambda u=card["url"]: _get(u), sleeper=sleeper)
                                desc = extract_detail_description(det_html)
                                details_fetched += 1
                            except SourceBlocked:
                                blocked = True
                                break
                            except Exception:
                                desc = ""
                        query_jobs.append(card_to_raw(card, desc, category))
                    if blocked or new_on_page == 0:
                        break
                outcomes.append(
                    QueryOutcome(
                        query=query,
                        jobs=query_jobs,
                        status="blocked" if blocked else "ok",
                        duration_ms=int((time.monotonic() - started) * 1000),
                        error="IranEstekhdam blocked detail fetch" if blocked else None,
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
