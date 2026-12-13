"""Indeed and LinkedIn via python-jobspy 1.3.0.

Verified against the installed package and the 1.3.0 source:
scrape_jobs(site_name, search_term, location, country_indeed, results_wanted,
hours_old, description_format, fetch_description, verbose) -> DataFrame.
Columns include id, site, job_url, title, company, location, date_posted,
job_type, interval, min_amount, max_amount, currency, is_remote, description.
City is not its own column; it is the first segment of location.
"""

from __future__ import annotations

import logging
import math
import re
import time
from collections.abc import Callable
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

from jobradar.config import COUNTRY_NAMES, AppConfig, parse_country_query
from jobradar.logging_setup import log_event
from jobradar.models import RawJob
from jobradar.pipeline.rules import TITLE_EXCLUDED_PATTERN, title_family
from jobradar.sources.base import QueryOutcome, SourceFailure, throttle

_COUNTRY_NAMES = {
    "poland": "PL",
    "polska": "PL",
    "netherlands": "NL",
    "the netherlands": "NL",
    "nederland": "NL",
    "germany": "DE",
    "deutschland": "DE",
    "estonia": "EE",
    "eesti": "EE",
    "sweden": "SE",
    "sverige": "SE",
}
# Verified live 2026-12-10: Indeed returns HTTP 400 / 0 rows for Estonia (EE).
INDEED_COUNTRIES = frozenset({"PL", "NL", "DE", "SE"})
_INTERVAL = {"yearly": "year", "monthly": "month", "hourly": "hour", "weekly": "unknown", "daily": "unknown"}


def _blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    text = str(value).strip()
    return text in {"", "None", "nan", "NaT", "NaN"}


def _text(value: Any) -> str | None:
    if _blank(value):
        return None
    return str(value).strip()


def _float(value: Any) -> float | None:
    if _blank(value):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _iso(value: Any) -> str | None:
    if _blank(value):
        return None
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:
            return _text(value)
    return _text(value)


def _bool(value: Any) -> bool:
    if _blank(value):
        return False
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes"}
    return bool(value)


def split_location(location: str | None) -> tuple[str | None, str | None]:
    if not location:
        return None, None
    parts = [part.strip() for part in location.split(",") if part.strip()]
    if not parts:
        return None, None
    if len(parts) == 1 and parts[0].casefold() in _COUNTRY_NAMES:
        return None, _COUNTRY_NAMES[parts[0].casefold()]
    country = _COUNTRY_NAMES.get(parts[-1].casefold())
    return parts[0], country


def source_id_from_row(row: dict[str, Any], source: str) -> str:
    raw_id = _text(row.get("id"))
    if raw_id:
        return raw_id
    url = _text(row.get("job_url")) or ""
    if source == "indeed":
        query = parse_qs(urlparse(url).query)
        if query.get("jk"):
            return query["jk"][0]
        match = re.search(r"jk=([a-z0-9]+)", url, re.I)
        if match:
            return match.group(1)
    match = re.search(r"/jobs/view/(\d+)", url)
    if match:
        return match.group(1)
    return url or "unknown"


def row_to_raw_job(row: dict[str, Any], source: str, default_country: str | None = None) -> RawJob | None:
    title = _text(row.get("title"))
    url = _text(row.get("job_url"))
    if not title or not url:
        return None
    location = _text(row.get("location"))
    city, country = split_location(location)
    if country is None and default_country:
        country = default_country.upper()
    remote = _bool(row.get("is_remote"))
    work_mode = "remote" if remote else _text(row.get("work_from_home_type"))
    interval = (_text(row.get("interval")) or "").lower()
    tags = []
    if remote:
        tags.append("remote")
    level = _text(row.get("job_level"))
    if level:
        tags.append(level)
    return RawJob(
        source=source,
        source_id=source_id_from_row(row, source),
        url=url,
        title=title,
        company=_text(row.get("company")),
        city=city,
        country=country,
        location_raw=location,
        work_mode_raw=work_mode,
        contract_raw=_text(row.get("job_type")),
        salary_min=_float(row.get("min_amount")),
        salary_max=_float(row.get("max_amount")),
        salary_currency=_text(row.get("currency")),
        salary_period=_INTERVAL.get(interval, "unknown" if interval else None),
        posted_at=_iso(row.get("date_posted")),
        description=_text(row.get("description")),
        tags=tags,
        # NaN / NaT become None: json.dumps would write NaN, which SQLite's JSON functions reject.
        raw={
            key: None if _blank(value) else (value if isinstance(value, (int, float, bool)) else _text(value))
            for key, value in row.items()
            if key != "description"
        },
    )


def _frame_rows(frame: Any) -> list[dict[str, Any]]:
    if frame is None:
        return []
    if hasattr(frame, "to_dict"):
        return frame.to_dict(orient="records")
    return list(frame)


def _call_scrape(kwargs: dict[str, Any]):
    from jobspy import scrape_jobs

    return scrape_jobs(**kwargs)


# JobSpy does not raise on a non-200 answer: it logs "LinkedIn response status code 429" on its
# own logger and returns what it had. Seen live on 2026-10-07 (4 LinkedIn queries got 429 while
# the run said ok), so the log records are captured to tell blocked and failed queries apart.
_JOBSPY_LOGGERS = {"indeed": "JobSpy:Indeed", "linkedin": "JobSpy:LinkedIn"}
_STATUS_CODE = re.compile(r"status code (\d{3})")


class _ErrorCollector(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.messages.append(record.getMessage())
        except Exception:
            self.messages.append(str(record.msg))


def _logged_problem(messages: list[str]) -> tuple[str, str] | None:
    """('blocked' | 'error', message) from JobSpy's error log lines, or None."""
    if not messages:
        return None
    for message in messages:
        match = _STATUS_CODE.search(message)
        if match and int(match.group(1)) in (403, 429):
            return "blocked", message[:300]
    return "error", messages[0][:300]


def collect_jobspy(
    source: str,
    queries: list[str],
    config: AppConfig,
    *,
    limit: int | None = None,
    dry_run: bool = False,
    sleeper: Callable[[float], None] = time.sleep,
    scraper: Callable[..., Any] | None = None,
    stop_flag: Callable[[], bool] | None = None,
    known_ids: set[str] | None = None,
    hours_old_for: dict[str, int] | None = None,
    pages: LinkedInPages | None = None,
    retry_pages: list[dict] | None = None,
) -> list[QueryOutcome]:
    """One outcome per query. Indeed queries are sent unquoted with ' -senior' appended.

    known_ids (LinkedIn): source ids whose job page is not opened (stored with text, or deleted by
    retention); their search card still counts as a sighting. hours_old_for: a look-back per
    query instead of run.hours_old (LinkedIn runs each query only every few days). pages
    (LinkedIn): filled with what was asked and what each job page gave. retry_pages (LinkedIn):
    stored jobs whose page came back without text, opened once more after the searches; those
    that give it back come as one more outcome (RETRY_QUERY)."""
    if source == "indeed":
        settings = config.sources.indeed
        per_query = limit or settings.results_per_query
        delay = settings.delay_seconds
        block_wait, block_waits = 0.0, 0
    elif source == "linkedin":
        settings = config.sources.linkedin
        per_query = limit or settings.results_per_query
        delay = settings.delay_seconds
        block_wait, block_waits = settings.block_wait_seconds, settings.block_waits
    else:
        raise SourceFailure(f"JobSpy does not collect {source}")
    if scraper is None:
        # JobSpy gives its logger a console handler only when it has none: imported after the
        # error collector is attached (a LinkedIn-only run), its error lines never reach the log.
        import jobspy  # noqa: F401
    paced = source == "linkedin" and scraper is None
    if paced and pages is None:
        pages = LinkedInPages()
    pacing = (
        _paced_linkedin_pages(settings.detail_delay_seconds, sleeper, set(known_ids or ()), pages)
        if paced
        else nullcontext()
    )
    with pacing as open_page:
        outcomes = _collect_queries(
            source, queries, config, per_query, delay, block_wait, block_waits, scraper or _call_scrape, sleeper, stop_flag,
            hours_old_for, pages,
        )
        if open_page is not None and retry_pages and not pages.stopped and not (stop_flag and stop_flag()):
            outcomes.append(_retry_pages(retry_pages, open_page, pages, stop_flag))
    return outcomes


# LinkedIn job pages (1.15.0). JobSpy's _fetch_details (1.2.0: _get_job_details) swallows every
# error and returns {}, so a page LinkedIn refused looked like a page without text, and the next
# page was asked for anyway: the "stop at the first 429" rule held for searches only. On
# 2026-10-17 five pages came back empty, one a SOC analyst role that then scored 25 without its text.
PAGE_OK, PAGE_EMPTY, PAGE_REFUSED, PAGE_LOGIN, PAGE_GONE, PAGE_ERROR = "ok", "empty", "refused", "login_wall", "gone", "error"
_REFUSED_STATUS = {403, 429, 999}  # 999: LinkedIn's own "request denied"
_LOGIN_MARKERS = ("/authwall", "/signup", "/login", "/checkpoint/")
RETRY_QUERY = "(job page retry)"  # source_runs.query of the pages opened once more


class LinkedInStopped(Exception):
    """Raised for every LinkedIn request after a refused page: nothing more is asked in this run."""


@dataclass
class LinkedInPages:
    """What one LinkedIn collection asked for and what the job pages gave (kept per run)."""

    searches: int = 0
    results: dict[str, str] = field(default_factory=dict)  # source id -> PAGE_* of each page opened
    skipped_known: int = 0
    skipped_title: int = 0  # senior / lead / manager: scoring caps them at 30
    skipped_family: int = 0  # no role family in the title: -30 and no LLM (0 of 244 reached 35)
    retry_ids: set[str] = field(default_factory=set)  # pages opened once more (linkedin_retry_pages)
    recovered: int = 0
    stopped: str | None = None  # why no more requests are sent, e.g. "job page answered 429"
    ip_fingerprint: str | None = None

    def count(self, *results: str) -> int:
        return sum(1 for value in self.results.values() if value in results)

    def used(self) -> bool:
        return bool(self.searches or self.results or self.skipped_known or self.skipped_title or self.skipped_family)

    def summary(self) -> dict[str, Any]:
        return {
            "searches": self.searches,
            "pages": len(self.results),
            "ok": self.count(PAGE_OK),
            "empty": self.count(PAGE_EMPTY),
            "refused": self.count(PAGE_REFUSED),
            "login_wall": self.count(PAGE_LOGIN),
            "other": self.count(PAGE_GONE, PAGE_ERROR),
            "skipped_known": self.skipped_known,
            "skipped_title": self.skipped_title,
            "skipped_family": self.skipped_family,
            "retried": len(self.retry_ids),
            "recovered": self.recovered,
        }


def page_result(response: Any, details: dict | None) -> str:
    """What a job page gave: the text, nothing, a refusal, the sign-in wall, gone, or an error."""
    if (details or {}).get("description"):
        return PAGE_OK
    if response is None:
        return PAGE_ERROR  # no answer (network error), or JobSpy did not ask
    url = str(getattr(response, "url", "") or "")
    if any(marker in url for marker in _LOGIN_MARKERS):
        return PAGE_LOGIN
    status = int(getattr(response, "status_code", 0) or 0)
    if status in _REFUSED_STATUS:
        return PAGE_REFUSED
    if status in (404, 410):
        return PAGE_GONE
    if status >= 400:
        return PAGE_ERROR
    return PAGE_EMPTY


def _observe(session: Any, pages: LinkedInPages, last: dict) -> None:
    """Count the searches, keep the answer of each job page, and refuse to send anything once a
    page was refused (JobSpy's search loop logs the LinkedInStopped error and ends)."""
    get = session.get

    def observed(url, *args, **kwargs):
        if pages.stopped:
            raise LinkedInStopped(f"no more requests: {pages.stopped}")
        page = "/jobs/view/" in str(url)
        if not page:
            pages.searches += 1
        response = get(url, *args, **kwargs)
        if page:
            last["response"] = response
        return response

    session.get = observed


@contextmanager
def _paced_linkedin_pages(delay: float, sleeper: Callable[[float], None], known: set[str], pages: LinkedInPages):
    """JobSpy opens the job page of every search result back to back, and LinkedIn answered 429
    after 20-45 such requests, opening again minutes later (2026-10-11). Wait before each page
    while a run collects; JobSpy is restored afterwards. Yields a function that opens one job page
    the same way (for retries).

    Pages of known jobs are not opened at all (119 of 200 on 2026-10-12 were): JobSpy takes {} as a
    page without details, and a sighting without text keeps the stored description. A page opened
    once is known for the rest of the run (the same job comes up in several searches). Nor are
    pages of senior / lead / manager titles, which scoring caps at 30 anyway (2026-10-17), nor of
    titles with no role family (1.15.0: 29 of 47 pages on 2026-10-17; such a title costs 30 points
    and gets no LLM pass, and none of 244 reached even 35): fewer requests keep the IP clear of
    LinkedIn's rate limit. The first refused page (429 / 403 / 999 or the sign-in wall) stops all
    further requests of the run, as a refused search does."""
    from jobspy.linkedin import LinkedIn
    from jobspy.model import DescriptionFormat, ScraperInput

    original_init = LinkedIn.__init__
    original = LinkedIn._fetch_details
    original_process = LinkedIn._process_job
    card = {"title": ""}
    last: dict[str, Any] = {}
    retry_scraper: list[Any] = []

    def init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        _observe(self.session, pages, last)

    def process(self, job_card, job_id):
        # JobSpy 1.3.0 reads the title from the card's h3; 1.2.0 read the span.sr-only.
        tag = job_card.find("h3", class_="base-search-card__title") or job_card.find("span", class_="sr-only")
        card["title"] = tag.get_text(strip=True) if tag else ""
        return original_process(self, job_card, job_id)

    def open_page(scraper, job_id: str) -> dict:
        source_id = f"li-{job_id}"
        known.add(source_id)
        throttle(delay, sleeper=sleeper)
        last["response"] = None
        details = original(scraper, job_id) or {}
        result = page_result(last.get("response"), details)
        pages.results[source_id] = result
        if result in (PAGE_REFUSED, PAGE_LOGIN):
            status = getattr(last.get("response"), "status_code", None)
            pages.stopped = "job page sent to sign-in" if result == PAGE_LOGIN else f"job page answered {status}"
            log_event("linkedin_page_refused", source_id=source_id, result=result, status=status)
        return details

    def paced(self, job_id):
        source_id = f"li-{job_id}"  # JobSpy's id, stored as source_id
        title = card["title"].casefold()
        if pages.stopped:
            return {}
        if source_id in known:
            pages.skipped_known += 1
            return {}
        if TITLE_EXCLUDED_PATTERN.search(title):
            pages.skipped_title += 1
            return {}
        if title and title_family(title) == "none":  # no title read: open it rather than guess
            pages.skipped_family += 1
            return {}
        return open_page(self, job_id)

    def open_again(job_id: str) -> dict:
        if not retry_scraper:
            scraper = LinkedIn()  # observed through the patched __init__
            scraper.scraper_input = ScraperInput(description_format=DescriptionFormat.MARKDOWN)
            retry_scraper.append(scraper)
        return open_page(retry_scraper[0], job_id)

    LinkedIn.__init__ = init
    LinkedIn._fetch_details = paced
    LinkedIn._process_job = process
    try:
        yield open_again
    finally:
        LinkedIn.__init__ = original_init
        LinkedIn._fetch_details = original
        LinkedIn._process_job = original_process


def _retry_pages(rows: list[dict], open_again: Callable[[str], dict], pages: LinkedInPages, stop_flag) -> QueryOutcome:
    """Open once more the pages of stored jobs that came back without text; a job whose page now
    gives it is returned with its stored search card, so storing it fills the description in."""
    started = time_ms()
    jobs: list[RawJob] = []
    for row in rows:
        if pages.stopped or (stop_flag and stop_flag()):
            break
        source_id = row["source_id"]
        if source_id in pages.results:
            continue  # opened by this run's search already
        pages.retry_ids.add(source_id)
        details = open_again(source_id.removeprefix("li-"))
        if pages.results.get(source_id) == PAGE_OK:
            job = row_to_raw_job(
                {**row["raw"], "description": details.get("description")},
                "linkedin",
                default_country=row.get("country"),
            )
            if job is not None:
                jobs.append(job)
                pages.recovered += 1
    if pages.stopped:
        return QueryOutcome(query=RETRY_QUERY, jobs=jobs, status="blocked", error=f"LinkedIn {pages.stopped}", duration_ms=time_ms() - started)
    return QueryOutcome(query=RETRY_QUERY, jobs=jobs, status="ok", duration_ms=time_ms() - started)


def _collect_queries(
    source: str,
    queries: list[str],
    config: AppConfig,
    per_query: int,
    delay: float,
    block_wait: float,
    block_waits: int,
    call: Callable[..., Any],
    sleeper: Callable[[float], None],
    stop_flag: Callable[[], bool] | None,
    hours_old_for: dict[str, int] | None = None,
    pages: LinkedInPages | None = None,
) -> list[QueryOutcome]:
    outcomes: list[QueryOutcome] = []
    waits_left = block_waits
    for index, query in enumerate(queries):
        if stop_flag and stop_flag():
            outcomes.append(QueryOutcome(query=query, status="skipped", error="stopped"))
            continue
        if index:
            throttle(delay, sleeper=sleeper)
        country_code, raw_query = parse_country_query(query, config.locations.country)
        location_name = COUNTRY_NAMES.get(country_code, country_code)
        search_term = f"{raw_query} -senior" if source == "indeed" else raw_query
        kwargs = {
            "site_name": [source],
            "search_term": search_term,
            "location": location_name,
            "results_wanted": per_query,
            "hours_old": (hours_old_for or {}).get(query, config.run.hours_old),
            "verbose": 0,
            # No user_agent: 1.2.0 ignored it and each site sent its own headers; 1.3.0 would send
            # run.user_agent instead, a change in what LinkedIn and Indeed see (left as it was).
        }
        if source == "indeed":
            kwargs["country_indeed"] = location_name
            kwargs["description_format"] = "markdown"
        else:
            kwargs["fetch_description"] = True
        started = time_ms()
        collector = _ErrorCollector()
        logger = logging.getLogger(_JOBSPY_LOGGERS[source])
        logger.addHandler(collector)
        blocked = False
        try:
            frame = call(kwargs)
            jobs = []
            for row in _frame_rows(frame):
                job = row_to_raw_job(row, source, default_country=country_code)
                if job:
                    jobs.append(job)
            problem = _logged_problem(collector.messages)
            if pages is not None and pages.stopped:
                # A refused job page: JobSpy logs refused searches only.
                problem = ("blocked", f"LinkedIn {pages.stopped}")
            if problem is None:
                outcomes.append(QueryOutcome(query=query, jobs=jobs, status="ok", duration_ms=time_ms() - started))
            else:
                # Jobs fetched before the failure are kept; the query is marked so the run is partial.
                status, message = problem
                outcomes.append(QueryOutcome(query=query, jobs=jobs, status=status, error=message, duration_ms=time_ms() - started))
                blocked = status == "blocked"
        except Exception as exc:
            status_code = getattr(exc, "status_code", None)
            message = str(exc)[:300]
            if pages is not None and pages.stopped:
                outcomes.append(QueryOutcome(query=query, status="blocked", error=f"LinkedIn {pages.stopped}", duration_ms=time_ms() - started))
                blocked = True
            elif status_code in (403, 429) or "429" in message or "403" in message:
                outcomes.append(QueryOutcome(query=query, status="blocked", error=message, duration_ms=time_ms() - started))
                blocked = True
            else:
                outcomes.append(QueryOutcome(query=query, status="error", error=message or type(exc).__name__, duration_ms=time_ms() - started))
        finally:
            logger.removeHandler(collector)
        if not blocked:
            continue
        if pages is not None and not pages.stopped:
            # A refused search stops the page retries too (10-18: three retries were opened after a 429).
            code = _STATUS_CODE.search(outcomes[-1].error or "")
            pages.stopped = f"search answered {code.group(1)}" if code else "search refused"
        if waits_left > 0 and index + 1 < len(queries):
            # LinkedIn's 429s lifted within minutes (2026-10-11): wait, then go on with the next query.
            waits_left -= 1
            log_event("source_waiting", source=source, after_query=query, seconds=block_wait)
            _wait_out(block_wait, sleeper, stop_flag)
            if pages is not None:
                pages.stopped = None  # asked again after the wait
            continue
        # Rate limited and no wait left: stop this source for the run instead of asking again.
        for remaining in queries[index + 1 :]:
            outcomes.append(QueryOutcome(query=remaining, status="skipped", error="source blocked"))
        break
    return outcomes


_WAIT_STEP_SECONDS = 5


def _wait_out(seconds: float, sleeper: Callable[[float], None], stop_flag: Callable[[], bool] | None) -> None:
    """Sleep in short steps so Stop still ends the run during a long wait."""
    remaining = seconds
    while remaining > 0:
        if stop_flag and stop_flag():
            return
        step = min(_WAIT_STEP_SECONDS, remaining)
        sleeper(step)
        remaining -= step


def time_ms() -> int:
    return int(time.monotonic() * 1000)
