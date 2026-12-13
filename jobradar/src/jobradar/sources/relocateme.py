"""Relocate.me collector (PL, NL, DE, EE, SE — 100% visa-sponsored relocation jobs).

robots.txt allows crawling /international-jobs/<country> and job pages.
Each job page embeds schema.org JobPosting JSON-LD with full description, employer,
city, and posting date. Senior/Lead/Manager URLs are skipped before opening detail pages.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urljoin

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

RELOCATEME_COUNTRIES = frozenset({"PL", "NL", "DE", "EE", "SE"})
_COUNTRY_SLUGS = {
    "PL": "poland",
    "NL": "netherlands",
    "DE": "germany",
    "EE": "estonia",
    "SE": "sweden",
}


def extract_job_links(html_text: str, country_slug: str, base_url: str) -> list[str]:
    """Return unique job detail URLs for the given country slug from a listing page."""
    soup = BeautifulSoup(html_text or "", "lxml")
    prefix = f"/{country_slug}/"
    links: list[str] = []
    seen: set[str] = set()
    for anchor in soup.select("a[href]"):
        href = str(anchor.get("href") or "").strip()
        if not href.startswith(prefix):
            continue
        # Job detail URLs have shape /<country>/<city>/<company>/<title-id>
        parts = [p for p in href.split("/") if p]
        if len(parts) < 4:
            continue
        full = urljoin(base_url.rstrip("/") + "/", href)
        if full not in seen:
            seen.add(full)
            links.append(full)
    return links


def _source_id_from_url(url: str) -> str:
    slug = url.rstrip("/").split("/")[-1]
    return slug or url


def parse_job_posting_ld(html_text: str) -> dict[str, Any] | None:
    """Extract schema.org JobPosting JSON-LD dict from a Relocate.me detail page."""
    soup = BeautifulSoup(html_text or "", "lxml")
    for script in soup.find_all("script", type="application/ld+json"):
        if not script.string:
            continue
        try:
            data = json.loads(script.string)
        except json.JSONDecodeError:
            continue
        items = data if isinstance(data, list) else [data]
        for obj in items:
            if isinstance(obj, dict) and obj.get("@type") == "JobPosting":
                return obj
    return None


def ld_to_raw(ld: dict[str, Any], url: str, country: str) -> RawJob | None:
    title = str(ld.get("title") or "").strip()
    if not title:
        return None
    folded = title.casefold()
    if TITLE_EXCLUDED_PATTERN.search(folded) or title_family(folded) == "none":
        return None
    org = ld.get("hiringOrganization") or {}
    company = str(org.get("name") if isinstance(org, dict) else org or "").strip() or None
    loc = ld.get("jobLocation")
    if isinstance(loc, list) and loc:
        loc = loc[0]
    address = (loc.get("address") if isinstance(loc, dict) else None) or {}
    city = str(address.get("addressLocality") or "").strip() or None
    raw_desc = str(ld.get("description") or "").strip()
    desc_text = BeautifulSoup(raw_desc, "lxml").get_text("\n", strip=True) if raw_desc else ""
    description = "\n\n".join(
        part for part in (desc_text, "Visa sponsorship and relocation support included (Relocate.me).") if part
    )
    emp = ld.get("employmentType")
    if isinstance(emp, list):
        emp = ", ".join(str(x) for x in emp if x)
    return RawJob(
        source="relocateme",
        source_id=_source_id_from_url(url),
        url=url,
        title=title,
        company=company,
        city=city,
        country=country.upper(),
        location_raw=f"{city}, {country.upper()}" if city else country.upper(),
        contract_raw=str(emp).strip() if emp else None,
        posted_at=str(ld.get("datePosted") or "").strip() or None,
        description=description,
        tags=["relocate.me", "relocation", "visa_sponsorship"],
        raw={"url": url, "identifier": ld.get("identifier")},
    )


def collect_relocateme(
    queries: list[str],
    config: AppConfig,
    *,
    known_ids: set[str] | None = None,
    limit: int | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    stop_flag: Callable[[], bool] | None = None,
    client: httpx.Client | None = None,
) -> list[QueryOutcome]:
    """Collect relocation-sponsored jobs from Relocate.me for each active country."""
    settings = config.sources.relocateme
    known = set(known_ids or ())
    base = settings.base_url.rstrip("/")
    outcomes: list[QueryOutcome] = []
    owns_client = client is None
    http = client or httpx.Client(
        headers={"User-Agent": config.run.user_agent, "Accept": "text/html, */*"},
        timeout=20.0,
        follow_redirects=True,
    )
    try:
        for index, query in enumerate(queries):
            if stop_flag and stop_flag():
                outcomes.append(QueryOutcome(query=query, status="skipped", error="stopped"))
                continue
            country, _label = parse_country_query(query, config.locations.country)
            slug = _COUNTRY_SLUGS.get(country)
            if not slug:
                outcomes.append(QueryOutcome(query=query, status="ok"))
                continue
            if index:
                throttle(settings.delay_seconds, sleeper=sleeper)
            started = int(time.monotonic() * 1000)
            try:
                def _fetch(target_url: str):
                    resp = http.get(target_url)
                    if is_blocked_status(resp.status_code) or looks_like_challenge(resp.text):
                        raise SourceBlocked(f"HTTP {resp.status_code} from relocate.me")
                    resp.raise_for_status()
                    return resp.text

                list_html = run_with_backoff(lambda u=f"{base}/international-jobs/{slug}": _fetch(u), sleeper=sleeper)
                links = extract_job_links(list_html, slug, base)
                jobs: list[RawJob] = []
                fetched = 0
                for url in links:
                    if stop_flag and stop_flag():
                        break
                    sid = _source_id_from_url(url)
                    if sid in known:
                        continue
                    # Skip obviously senior/lead/manager URLs before spending a detail request.
                    slug_words = sid.replace("-", " ").casefold()
                    if TITLE_EXCLUDED_PATTERN.search(slug_words):
                        continue
                    if fetched >= settings.max_details_per_run:
                        break
                    if fetched > 0:
                        throttle(settings.delay_seconds, sleeper=sleeper)
                    try:
                        detail_html = _fetch(url)
                    except SourceBlocked:
                        raise
                    except Exception:
                        continue
                    fetched += 1
                    ld = parse_job_posting_ld(detail_html)
                    if not ld:
                        continue
                    job = ld_to_raw(ld, url, country)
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
