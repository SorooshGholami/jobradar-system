"""DevITjobs.nl (NL) and GermanTechJobs.de (DE) collector.

Both boards share the same schema:
  - GET {base}/api/jobsLight  -> full active catalog (metadata, salary, workplace, hasVisaSponsorship)
  - GET {base}/rss -> full job descriptions in one download

Zero per-job detail requests are needed. Senior/Lead and off-domain titles are filtered out
before returning jobs.
"""

from __future__ import annotations

import html
import re
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse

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

DEVITJOBS_COUNTRIES = frozenset({"NL", "DE"})
_RSS_PATHS = {"NL": "/rss", "DE": "/rss"}
_EXCLUDED_LEVELS = {"senior", "lead", "principal", "expert", "manager"}
_ITEM_RE = re.compile(r"<item>(.*?)</item>", re.DOTALL | re.IGNORECASE)
_LINK_RE = re.compile(r"<link>(.*?)</link>", re.DOTALL | re.IGNORECASE)
_DESC_RE = re.compile(r"<description>(.*?)</description>", re.DOTALL | re.IGNORECASE)
_PUB_RE = re.compile(r"<pubDate>(.*?)</pubDate>", re.DOTALL | re.IGNORECASE)


def _strip_cdata(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("<![CDATA["):
        cleaned = cleaned[9:]
    if cleaned.endswith("]]>"):
        cleaned = cleaned[:-3]
    return cleaned.strip()


def _html_to_text(raw: str | None) -> str:
    if not raw:
        return ""
    return BeautifulSoup(raw, "lxml").get_text("\n", strip=True)


def _rss_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(value.strip()).isoformat(timespec="seconds")
    except Exception:
        return None


def parse_rss_descriptions(xml_text: str) -> dict[str, tuple[str, str | None]]:
    """Map jobUrl slug -> (plain description text, ISO pubDate) from the RSS feed.

    Uses regex per <item> rather than strict XML parsing because descriptions occasionally
    contain unclosed CDATA markers.
    """
    descriptions: dict[str, tuple[str, str | None]] = {}
    for block in _ITEM_RE.findall(xml_text or ""):
        link_match = _LINK_RE.search(block)
        if not link_match:
            continue
        raw_link = html.unescape(_strip_cdata(link_match.group(1)))
        slug = urlparse(raw_link).path.rstrip("/").split("/")[-1]
        if not slug:
            continue
        desc_match = _DESC_RE.search(block)
        desc_text = _html_to_text(_strip_cdata(desc_match.group(1))) if desc_match else ""
        pub_match = _PUB_RE.search(block)
        pub_iso = _rss_date(_strip_cdata(pub_match.group(1))) if pub_match else None
        descriptions[slug] = (desc_text, pub_iso)
    return descriptions


def _float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        num = float(value)
        return num if num > 0 else None
    except (TypeError, ValueError):
        return None


def item_to_raw(
    item: dict[str, Any],
    country: str,
    base_url: str,
    rss_entry: tuple[str, str | None] | None,
    *,
    cutoff_iso: str | None = None,
) -> RawJob | None:
    if item.get("isPaused"):
        return None
    slug = str(item.get("jobUrl") or "").strip()
    title = str(item.get("name") or "").strip()
    if not slug or not title:
        return None
    level = str(item.get("expLevel") or "").strip()
    if level.casefold() in _EXCLUDED_LEVELS:
        return None
    folded_title = title.casefold()
    if TITLE_EXCLUDED_PATTERN.search(folded_title) or title_family(folded_title) == "none":
        return None

    desc_text, pub_iso = rss_entry or ("", None)
    posted_at = str(item.get("activeFrom") or pub_iso or "").strip() or None
    if cutoff_iso and posted_at and posted_at[:10] < cutoff_iso[:10]:
        return None
    visa = str(item.get("hasVisaSponsorship") or "").strip()
    extra_lines: list[str] = []
    # Only record explicit "Yes": both boards default to "No" for >99% of listings when the
    # employer leaves the field untouched, so injecting "Visa sponsorship: No" causes false -40s.
    if visa.casefold() == "yes":
        extra_lines.append("Visa sponsorship: Yes")
    techs = [str(t).strip() for t in (item.get("technologies") or []) if str(t).strip()]
    if techs:
        extra_lines.append("Technologies: " + ", ".join(techs))
    description = "\n\n".join(part for part in (desc_text, "\n".join(extra_lines)) if part) or None

    base = base_url.rstrip("/")
    host = urlparse(base).netloc.lower().removeprefix("www.")
    city = str(item.get("actualCity") or item.get("cityCategory") or "").strip() or None
    workplace = str(item.get("workplace") or "").strip() or None
    sal_min = _float(item.get("annualSalaryFrom"))
    sal_max = _float(item.get("annualSalaryTo"))
    tags = [host]
    if level:
        tags.append(level)
    if workplace:
        tags.append(workplace)
    if visa.casefold() == "yes":
        tags.append("visa_sponsorship")
    tags.extend(techs[:6])

    return RawJob(
        source="devitjobs",
        source_id=f"{country.lower()}-{slug}",
        url=f"{base}/jobs/{slug}",
        title=title,
        company=str(item.get("company") or "").strip() or None,
        city=city,
        country=country.upper(),
        location_raw=f"{city}, {country.upper()}" if city else country.upper(),
        work_mode_raw=workplace,
        contract_raw=str(item.get("jobType") or "").strip() or None,
        salary_min=sal_min,
        salary_max=sal_max,
        salary_currency="EUR" if (sal_min or sal_max) else None,
        salary_period="year" if (sal_min or sal_max) else None,
        posted_at=posted_at,
        description=description,
        tags=tags,
        raw={
            "board": host,
            "slug": slug,
            "expLevel": level or None,
            "hasVisaSponsorship": visa or None,
            "workplace": workplace,
            "techCategory": item.get("techCategory"),
        },
    )


def _fetch_text(client: httpx.Client, url: str) -> str:
    response = client.get(url)
    if is_blocked_status(response.status_code) or looks_like_challenge(response.text):
        raise SourceBlocked(f"HTTP {response.status_code} from {urlparse(url).netloc}")
    response.raise_for_status()
    return response.text


def collect_devitjobs(
    queries: list[str],
    config: AppConfig,
    *,
    limit: int | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    stop_flag: Callable[[], bool] | None = None,
    client: httpx.Client | None = None,
) -> list[QueryOutcome]:
    """Collect active IT listings from DevITjobs.nl (NL) and GermanTechJobs.de (DE)."""
    settings = config.sources.devitjobs
    boards = {k.upper(): v for k, v in settings.boards.items()}
    outcomes: list[QueryOutcome] = []
    owns_client = client is None
    http = client or httpx.Client(
        headers={"User-Agent": config.run.user_agent, "Accept": "application/json, application/xml, */*"},
        timeout=30.0,
        follow_redirects=True,
    )
    try:
        for index, query in enumerate(queries):
            if stop_flag and stop_flag():
                outcomes.append(QueryOutcome(query=query, status="skipped", error="stopped"))
                continue
            country, _label = parse_country_query(query, config.locations.country)
            base = boards.get(country)
            if not base:
                outcomes.append(QueryOutcome(query=query, status="ok"))
                continue
            if index:
                throttle(settings.delay_seconds, sleeper=sleeper)
            started = int(time.monotonic() * 1000)
            try:
                light_body = run_with_backoff(lambda u=f"{base.rstrip('/')}/api/jobsLight": _fetch_text(http, u), sleeper=sleeper)
                import json

                items = json.loads(light_body)
                if not isinstance(items, list):
                    raise ValueError("Expected list from /api/jobsLight")
                rss_map: dict[str, tuple[str, str | None]] = {}
                rss_path = _RSS_PATHS.get(country, "/rss")
                try:
                    rss_body = _fetch_text(http, f"{base.rstrip('/')}{rss_path}")
                    rss_map = parse_rss_descriptions(rss_body)
                except Exception:
                    # Keep structured jobsLight data even if RSS temporarily fails.
                    rss_map = {}
                jobs: list[RawJob] = []
                max_age_days = max(config.run.keep_jobs_days * 2, 30) if config.run.keep_jobs_days > 0 else 0
                cutoff_iso = (
                    (datetime.now(timezone.utc) - timedelta(days=max_age_days)).date().isoformat()
                    if max_age_days > 0
                    else None
                )
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    slug = str(item.get("jobUrl") or "").strip()
                    job = item_to_raw(item, country, base, rss_map.get(slug), cutoff_iso=cutoff_iso)
                    if job is not None:
                        jobs.append(job)
                        if limit and len(jobs) >= limit:
                            break
                outcomes.append(
                    QueryOutcome(query=query, jobs=jobs, status="ok", duration_ms=int(time.monotonic() * 1000) - started)
                )
            except SourceBlocked as exc:
                outcomes.append(
                    QueryOutcome(query=query, status="blocked", error=str(exc)[:300], duration_ms=int(time.monotonic() * 1000) - started)
                )
            except Exception as exc:
                outcomes.append(
                    QueryOutcome(query=query, status="error", error=describe_error(exc)[:300], duration_ms=int(time.monotonic() * 1000) - started)
                )
    finally:
        if owns_client:
            http.close()
    return outcomes
