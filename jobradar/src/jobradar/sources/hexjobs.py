"""Hexjobs MCP collector.

Endpoint https://mcp.hexjobs.com/mcp, no authentication. Transport verified
against mcp 2.3.0: mcp.Client(url) speaks streamable HTTP and exposes
list_tools() and call_tool(name, arguments).

Experience levels read from available_experience_levels on 2026-10-04:
SENIOR, MID, EXPERT, JUNIOR, MANAGER, LEAD, TRAINEE, Specjalista,
Starszy specjalista, Kierownik/Manager, Dyrektor, Praktykant / stażysta,
Asystent. Trainee / junior / mid are MID, JUNIOR, TRAINEE and
Praktykant / stażysta. Senior, expert, lead and manager values are excluded.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from typing import Any

from bs4 import BeautifulSoup

from jobradar.config import AppConfig, parse_country_query
from jobradar.logging_setup import log_event
from jobradar.models import RawJob
from jobradar.pipeline.rules import TITLE_EXCLUDED_PATTERN
from jobradar.sources.base import QueryOutcome, SourceBlocked, SourceFailure, describe_error

# Verified live via available_countries (2026-12-10): PL, DE, AT, NL (SE and EE have 0 offers).
HEXJOBS_COUNTRIES = frozenset({"PL", "DE", "NL", "AT"})

RETRY_DELAY_SECONDS = 10
# The search tool returns at most 100 offers per call; deeper results come with an offset.
PAGE_SIZE = 100
# A lost connection ends the MCP session; it is opened again at most MAX_SESSIONS times in all.
MAX_SESSIONS = 3
RECONNECT_DELAY_SECONDS = 30

# Names that mean trainee, junior or mid. Matched against the live vocabulary.
_INCLUDE = ("junior", "trainee", "praktykant", "staż", "staz", "intern", "entry")
_EXCLUDE = ("senior", "starszy", "lead", "expert", "manager", "kierownik", "dyrektor", "director")
_EXACT = {"mid", "junior", "trainee"}


def select_experience_levels(names: list[str]) -> list[str]:
    chosen = []
    for name in names:
        folded = name.casefold()
        if any(token in folded for token in _EXCLUDE):
            continue
        if folded in _EXACT or any(token in folded for token in _INCLUDE):
            chosen.append(name)
    return chosen


def _tool_payload(result: Any) -> Any:
    if getattr(result, "isError", False) or getattr(result, "is_error", False):
        raise SourceFailure("Hexjobs tool returned an error")
    chunks = []
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if text:
            chunks.append(text)
    raw = "\n".join(chunks).strip()
    if not raw:
        raise SourceFailure("Hexjobs tool returned an empty body")
    return json.loads(raw)


def _company_name(company: Any) -> str | None:
    if isinstance(company, dict):
        name = company.get("name") or company.get("companyName")
        return str(name).strip() if name else None
    if isinstance(company, str) and company.strip():
        return company.strip()
    return None


def _city(location: Any) -> str | None:
    if isinstance(location, dict):
        city = location.get("city") or location.get("name")
        return str(city).strip() if city else None
    if isinstance(location, str) and location.strip():
        return location.strip()
    return None


def _period(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    folded = value.casefold()
    if "month" in folded or "mies" in folded:
        return "month"
    if "year" in folded or "rok" in folded or "annual" in folded:
        return "year"
    if "hour" in folded or "godz" in folded:
        return "hour"
    return "unknown"


def _salary(payload: dict) -> tuple[float | None, float | None, str | None, str | None]:
    raw = payload.get("salaries", payload.get("salary"))
    items = raw if isinstance(raw, list) else [raw] if isinstance(raw, dict) else []
    for item in items:
        if not isinstance(item, dict):
            continue
        minimum = item.get("min", item.get("from", item.get("salaryMin")))
        maximum = item.get("max", item.get("to", item.get("salaryMax")))
        currency = item.get("currency") or item.get("currencyCode")
        period = _period(item.get("period") or item.get("interval") or item.get("unit") or item.get("type"))
        if any(value is not None for value in (minimum, maximum, currency)):
            return _num(minimum), _num(maximum), currency, period
    return None, None, None, None


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "\n".join(_text(item) for item in value if item)
    if isinstance(value, dict):
        return "\n".join(f"{key}: {_text(item)}" for key, item in value.items())
    text = str(value)
    if "<" in text and ">" in text:
        return BeautifulSoup(text, "lxml").get_text("\n", strip=True)
    return text.strip()


def _work_mode(offer: dict) -> str | None:
    modes = offer.get("workModes") or []
    if isinstance(modes, str):
        modes = [modes]
    labels = [str(mode) for mode in modes if mode]
    if offer.get("isRemote") and not labels:
        return "remote"
    return ", ".join(labels) or None


def _contract(offer: dict) -> str | None:
    kinds = offer.get("contractTypes") or offer.get("employmentType") or []
    if isinstance(kinds, str):
        kinds = [kinds]
    labels = [str(kind) for kind in kinds if kind]
    return ", ".join(labels) or None


def offer_to_raw(summary: dict, detail: dict | None, country: str) -> RawJob | None:
    source = detail or summary
    slug = str(source.get("slug") or summary.get("slug") or "").strip()
    title = str(source.get("title") or summary.get("title") or "").strip()
    hexjobs_url = str(source.get("url") or summary.get("url") or "").strip()
    # Link to the board the offer came from (justjoin.it, pracuj.pl, theprotocol.it, ...).
    original_url = str(source.get("originalUrl") or summary.get("originalUrl") or "").strip()
    original_url = re.sub(r"(?<!:)/{2,}", "/", original_url)  # justjoin.it links come as "justjoin.it//job-offer/..."
    url = original_url or hexjobs_url
    board = str(source.get("source") or summary.get("source") or "").strip()
    if not slug or not title or not url:
        return None
    description_parts = [
        _text(source.get("description")),
        _text(source.get("responsibilities")),
        _text(source.get("requirements")),
        _text(source.get("benefits")),
    ]
    description = "\n\n".join(part for part in description_parts if part)
    minimum, maximum, currency, period = _salary(source)
    tags = []
    for key in ("experienceLevels", "contractTypes", "workModes"):
        values = source.get(key) or []
        if isinstance(values, list):
            tags.extend(str(value) for value in values)
    if board:
        tags.append(board)
    # Not updatedAt: Hexjobs re-crawls every offer, so it is the day of its last crawl (it moved
    # every old offer to "today"). publishedAt was null on every offer read on 2026-10-12; the
    # panel then shows when JobRadar first found the offer.
    posted = source.get("publishedAt") or summary.get("publishedAt")
    return RawJob(
        source="hexjobs",
        source_id=slug,
        url=url,
        title=title,
        company=_company_name(source.get("company")),
        city=_city(source.get("location")),
        country=(source.get("country") or country or "PL"),
        location_raw=_city(source.get("location")),
        work_mode_raw=_work_mode(source),
        contract_raw=_contract(source),
        salary_min=minimum,
        salary_max=maximum,
        salary_currency=currency if isinstance(currency, str) else None,
        salary_period=period,
        posted_at=str(posted) if posted else None,
        description=description or None,
        tags=tags,
        raw={
            "slug": slug,
            "experienceLevels": source.get("experienceLevels"),
            "workModes": source.get("workModes"),
            "board": board or None,
            "hexjobs_url": hexjobs_url or None,
            "expires_at": source.get("expirationDate") or summary.get("expirationDate"),
        },
    )


def detail_order(ranked: list[list[str]], known: set[str]) -> list[str]:
    """Unseen slugs in the order their detail pages are fetched: the best-ranked unseen offer of
    every query, then the second of every query, and so on.

    Fetched query by query, the daily budget was spent by the first 11 of 59 queries and the
    other 48 (network, SOC, security, help desk, DevOps, IoT, web) got no new Hexjobs offer
    (2026-10-12 and 10-13)."""
    queues = [[slug for slug in slugs if slug and slug not in known] for slugs in ranked]
    order: list[str] = []
    seen: set[str] = set()
    for rank in range(max((len(queue) for queue in queues), default=0)):
        for queue in queues:
            if rank < len(queue) and queue[rank] not in seen:
                seen.add(queue[rank])
                order.append(queue[rank])
    return order


async def _collect_async(
    queries: list[str],
    config: AppConfig,
    *,
    known_slugs: set[str],
    limit: int | None,
    sleeper: Callable[[float], None],
    stop_flag: Callable[[], bool] | None,
    session_factory: Callable | None,
) -> list[QueryOutcome]:
    from mcp import Client

    endpoint = config.sources.hexjobs.endpoint
    delay = config.sources.hexjobs.delay_seconds
    wanted = limit or config.sources.hexjobs.limit
    outcomes: list[QueryOutcome] = []
    pending = list(queries)
    # Every query is searched first; the detail pages come after, shared out by detail_order.
    searched: list[tuple[QueryOutcome, str, list[dict]]] = []
    plan: list[str] | None = None  # slugs whose detail page is still to be fetched
    over_budget = 0
    failed = 0
    # Detail pages fetched in this run, so an offer found by several queries is fetched once.
    fetched: dict[str, dict | None] = {}
    blocked = False

    async def _sleep(seconds: float) -> None:
        if seconds > 0:
            await asyncio.to_thread(sleeper, seconds)

    async def _levels(client) -> set[str]:
        levels_payload = _tool_payload(await client.call_tool("available_experience_levels", {}))
        names = [item["name"] if isinstance(item, dict) else str(item) for item in levels_payload.get("experience_levels", [])]
        levels = select_experience_levels(names)
        if not levels:
            raise SourceFailure("Hexjobs returned no trainee, junior or mid experience levels")
        return set(levels)

    async def _search_page(client, country: str, raw_query: str, offset: int, size: int) -> list[dict]:
        args: dict[str, Any] = {
            "query": raw_query,
            "country": country,
            "categories": ["IT"],
            # No experience_levels filter: only theprotocol.it fills levels, so the
            # filter dropped every justjoin.it, nofluffjobs and pracuj.pl offer.
            "limit": size,
            "offset": offset,
        }
        cities = config.locations.cities_for(country)
        if cities:
            args["cities"] = cities
        search = _tool_payload(await client.call_tool("search", args))
        return search.get("offers") or []

    async def _search_once(client, wanted_levels: set[str], country: str, raw_query: str) -> list[dict]:
        summaries: list[dict] = []
        while len(summaries) < wanted:
            if summaries:
                await _sleep(delay)
            size = min(PAGE_SIZE, wanted - len(summaries))
            page = await _search_page(client, country, raw_query, len(summaries), size)
            summaries += page
            if len(page) < size:
                break  # no deeper results
        kept: list[dict] = []
        for summary in summaries:
            offer_levels = summary.get("experienceLevels") or []
            if offer_levels and not set(offer_levels) & wanted_levels:
                continue  # senior / expert / lead / manager only
            if TITLE_EXCLUDED_PATTERN.search(str(summary.get("title") or "").casefold()):
                continue  # would be capped by scoring anyway; skip the detail fetch
            kept.append(summary)
        return kept

    async def _query(client, wanted_levels: set[str], query: str) -> None:
        nonlocal blocked
        country, raw_query = parse_country_query(query, config.locations.country)
        started = int(time.monotonic() * 1000)
        for attempt in (1, 2):
            try:
                found = await _search_once(client, wanted_levels, country, raw_query)
            except SourceBlocked as exc:
                outcomes.append(QueryOutcome(query=query, status="blocked", error=str(exc)[:500]))
                blocked = True
                return
            except Exception as exc:
                message = describe_error(exc)[:500]
                if any(code in message for code in ("429", "403")):
                    outcomes.append(QueryOutcome(query=query, status="blocked", error=message))
                    blocked = True
                    return
                if attempt == 1:
                    # One retry for transient errors such as "SSE stream ended without a response".
                    log_event("source_retry", source="hexjobs", query=query, error=type(exc).__name__)
                    await _sleep(RETRY_DELAY_SECONDS)
                    continue
                outcomes.append(QueryOutcome(query=query, status="error", error=message))
                return
            outcome = QueryOutcome(query=query, status="ok", duration_ms=int(time.monotonic() * 1000) - started)
            outcomes.append(outcome)
            searched.append((outcome, country, found))
            return

    async def _fetch_details(client) -> None:
        nonlocal blocked, failed
        while plan and not blocked and not (stop_flag and stop_flag()):
            slug = plan[0]
            await _sleep(delay)
            try:
                payload = _tool_payload(await client.call_tool("offer", {"slug": slug}))
            except Exception as exc:
                message = describe_error(exc)[:500]
                if any(code in message for code in ("429", "403")):
                    log_event("hexjobs_details_blocked", error=message, details_left=len(plan))
                    blocked = True
                    return
                failed += 1  # left unseen: a later run tries it again
                plan.pop(0)
                continue
            fetched[slug] = payload if isinstance(payload, dict) and payload.get("found", True) else None
            known_slugs.add(slug)
            plan.pop(0)

    async def _work(client) -> None:
        nonlocal plan, over_budget
        if pending:
            wanted_levels = await _levels(client)
            while pending:
                query = pending[0]
                if blocked:
                    outcomes.append(QueryOutcome(query=query, status="skipped", error="source blocked"))
                elif stop_flag and stop_flag():
                    outcomes.append(QueryOutcome(query=query, status="skipped", error="stopped"))
                else:
                    if outcomes:
                        await _sleep(delay)
                    await _query(client, wanted_levels, query)
                pending.pop(0)
        if plan is None:
            order = detail_order([[str(s.get("slug") or "") for s in found] for _outcome, _country, found in searched], known_slugs)
            plan = order[: config.sources.hexjobs.max_details_per_run]
            over_budget = len(order) - len(plan)
        await _fetch_details(client)

    factory = session_factory or (lambda: Client(endpoint))
    sessions = 0
    while True:
        sessions += 1
        try:
            async with factory() as client:
                await _work(client)
            break
        except SourceFailure:
            raise
        except Exception as exc:
            # A dropped connection ends the whole session: the MCP client's task group cancels the
            # call in progress and raises one ExceptionGroup here, so per-query handling never
            # sees it (2026-10-13: the internet dropped 14 minutes into the run and every offer
            # collected so far was lost). Keep what was collected, open a new session and go on.
            reason = describe_error(exc)
            left = {"queries_left": len(pending), "details_left": len(plan or [])}
            if sessions < MAX_SESSIONS and not (stop_flag and stop_flag()):
                log_event("source_reconnect", source="hexjobs", error=reason, **left)
                await _sleep(RECONNECT_DELAY_SECONDS)
                continue
            log_event("source_session_lost", source="hexjobs", error=reason, **left)
            if not pending:
                break
            outcomes.extend(QueryOutcome(query=query, status="error", error=f"connection lost: {reason}"[:500]) for query in pending)
            pending.clear()
            sessions = 0  # the queries searched so far still get their detail pages

    for outcome, country, found in searched:
        for summary in found:
            slug = str(summary.get("slug") or "")
            if slug not in known_slugs:
                continue  # not stored without its text: still unseen, so a later run fetches it
            job = offer_to_raw(summary, fetched.get(slug), country)
            if job:
                outcome.jobs.append(job)
    deferred = over_budget + len(plan or []) + failed
    if deferred:
        log_event(
            "hexjobs_details_deferred",
            offers=deferred,
            failed=failed,
            max_details_per_run=config.sources.hexjobs.max_details_per_run,
        )
    return outcomes


def collect_hexjobs(
    queries: list[str],
    config: AppConfig,
    *,
    known_slugs: set[str] | None = None,
    limit: int | None = None,
    sleeper: Callable[[float], None] | None = None,
    stop_flag: Callable[[], bool] | None = None,
    session_factory: Callable | None = None,
) -> list[QueryOutcome]:
    import time

    return asyncio.run(
        _collect_async(
            queries,
            config,
            known_slugs=set(known_slugs or set()),
            limit=limit,
            sleeper=sleeper or time.sleep,
            stop_flag=stop_flag,
            session_factory=session_factory,
        )
    )
