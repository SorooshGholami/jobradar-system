"""LinkedIn job pages (1.15.0): each page's result, a refusal stops every later request, pages of
titles with no role family are not opened, a page that came back without text gets one more try,
and each run keeps its numbers with a keyed IP fingerprint. No request leaves the machine: JobSpy's
session is a stand-in that answers from a script."""

import stat
from datetime import datetime, timedelta, timezone

import pytest
import requests
from bs4 import BeautifulSoup

import jobradar.sources.jobspy_source as module
from jobradar.db import connect, migrate, upsert_job
from jobradar.models import RawJob
from jobradar.netcheck import ip_fingerprint, public_ip
from jobradar.pipeline.normalize import description_sha
from jobradar.pipeline.rules import title_family, title_stage
from jobradar.pipeline.run import linkedin_retry_pages, record_linkedin_run

NOW = datetime(2026, 10, 18, 12, tzinfo=timezone.utc)
TEXT = '<div class="show-more-less-html__markup"><p>Linux administration, monitoring, Bash.</p></div>'


def _response(status: int, body: str = "", url: str = "https://www.linkedin.com/jobs/view/0") -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = body.encode()
    response.url = url
    return response


class FakeSession:
    """Answers job pages from `answers` (job id -> response) and searches with no cards."""

    def __init__(self, answers):
        self.answers = answers
        self.searches = []  # search pages in order; after them, searches find nothing
        self.urls = []
        self.headers = {}

    def get(self, url, *args, **kwargs):
        self.urls.append(url)
        if "/jobs/view/" in url:
            return self.answers[url.rsplit("/", 1)[-1]]
        return _response(200, self.searches.pop(0) if self.searches else "", url)


@pytest.fixture
def linkedin(monkeypatch):
    """LinkedIn scrapers made while a test runs get a FakeSession (shared, so its urls can be read)."""
    import jobspy.linkedin

    session = FakeSession({})
    monkeypatch.setattr(jobspy.linkedin, "create_session", lambda **kwargs: session)
    return session


def _card(title: str) -> BeautifulSoup:
    html = (
        f'<div class="base-search-card"><span class="sr-only">{title}</span>'
        f'<h3 class="base-search-card__title">{title}</h3>'
        '<h4 class="base-search-card__subtitle"><a href="https://pl.linkedin.com/company/acme">Acme</a></h4>'
        '<div class="base-search-card__metadata"><span class="job-search-card__location">Warsaw, Mazowieckie, Poland</span></div></div>'
    )
    return BeautifulSoup(html, "html.parser").find("div")


def test_the_title_alone_gives_the_role_family():
    assert title_family("Linux Administrator") != "none"
    assert title_family("Junior NOC Engineer") != "none"
    assert title_family("Payments Support Specialist EMEA") == "none"
    assert title_family("") == "none"


def test_each_page_has_a_result_and_the_first_refusal_stops_every_later_request(linkedin):
    """2026-10-17: JobSpy swallowed refused pages and opened the next one anyway."""
    from jobspy.linkedin import LinkedIn
    from jobspy.model import DescriptionFormat, ScraperInput

    linkedin.answers.update({
        "1": _response(200, TEXT),
        "4": _response(200, "<html>no text</html>"),
        "5": _response(429),
    })
    pages, waits = module.LinkedInPages(), []
    with module._paced_linkedin_pages(10, waits.append, {"li-9"}, pages):
        scraper = LinkedIn()
        scraper.scraper_input = ScraperInput(description_format=DescriptionFormat.HTML, fetch_description=True)
        posts = {
            job_id: scraper._process_job(_card(title), job_id)
            for job_id, title in (
                ("1", "Linux Administrator"),
                ("2", "Payments Support Specialist"),  # no role family: not opened
                ("3", "Senior Linux Engineer"),  # capped at 30: not opened
                ("9", "NOC Engineer"),  # stored with text already: not opened
                ("4", "NOC Engineer"),
                ("5", "Network Administrator"),
                ("6", "Linux Administrator II"),  # after the refusal: not opened
            )
        }
        with pytest.raises(module.LinkedInStopped):
            scraper.session.get("https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?")
    assert [url.rsplit("/", 1)[-1] for url in linkedin.urls] == ["1", "4", "5"]
    assert pages.results == {"li-1": "ok", "li-4": "empty", "li-5": "refused"}
    assert (pages.skipped_family, pages.skipped_title, pages.skipped_known) == (1, 1, 1)
    assert pages.stopped == "job page answered 429"
    assert len(waits) == 3 and all(10 <= wait <= 15 for wait in waits)
    assert "Linux administration" in posts["1"].description and posts["6"].description is None
    assert LinkedIn.__init__.__name__ == "__init__"  # JobSpy is left as it was


def test_a_whole_linkedin_search_through_jobspy(loaded, linkedin):
    """JobSpy 1.3.0 end to end with the pacing in place (2026-10-19): the search page's cards, the
    title read for the skip rules, one job page opened and none for a title with no role family,
    and JobSpy's own browser headers rather than run.user_agent."""
    config, _profile = loaded
    config.sources.linkedin.detail_delay_seconds = 0

    def card(job_id, title):
        return (
            f'<li><div class="base-card base-search-card" data-entity-urn="urn:li:jobPosting:{job_id}">'
            f'<a class="base-card__full-link" href="https://pl.linkedin.com/jobs/view/x-{job_id}"><span class="sr-only">{title}</span></a>'
            f'<h3 class="base-search-card__title">{title}</h3>'
            '<h4 class="base-search-card__subtitle"><a href="https://pl.linkedin.com/company/acme?trk=x">Acme</a></h4>'
            '<span class="job-search-card__location">Warsaw, Mazowieckie, Poland</span>'
            '<time class="job-search-card__listdate" datetime="2026-10-18">1 day ago</time></div></li>'
        )

    linkedin.searches.append(card("101", "Linux Administrator") + card("102", "Payments Support Specialist"))
    linkedin.answers["101"] = _response(200, TEXT)
    pages = module.LinkedInPages()
    outcomes = module.collect_jobspy("linkedin", ["linux administrator"], config, sleeper=lambda _s: None, pages=pages)
    assert [(item.status, item.fetched) for item in outcomes] == [("ok", 2)]
    jobs = {job.source_id: job for job in outcomes[0].jobs}
    assert "Linux administration" in jobs["li-101"].description and jobs["li-102"].description is None
    assert (jobs["li-101"].company, jobs["li-101"].city, jobs["li-101"].country) == ("Acme", "Warsaw", "PL")
    assert pages.results == {"li-101": "ok"} and pages.skipped_family == 1 and pages.searches == 1
    assert [url.rsplit("/", 1)[-1] for url in linkedin.urls] == ["search", "101"]
    assert "JobRadar" not in linkedin.headers.get("user-agent", "")


def test_the_sign_in_wall_counts_as_a_refusal(linkedin):
    from jobspy.linkedin import LinkedIn
    from jobspy.model import DescriptionFormat, ScraperInput

    linkedin.answers["7"] = _response(200, "<html>Sign in</html>", "https://www.linkedin.com/authwall?trk=job")
    pages = module.LinkedInPages()
    with module._paced_linkedin_pages(0, lambda _s: None, set(), pages):
        scraper = LinkedIn()
        scraper.scraper_input = ScraperInput(description_format=DescriptionFormat.HTML, fetch_description=True)
        scraper._process_job(_card("Linux Administrator"), "7")
    assert pages.results == {"li-7": "login_wall"} and pages.stopped == "job page sent to sign-in"


def test_page_results():
    assert module.page_result(None, {"description": "text"}) == "ok"
    assert module.page_result(None, {}) == "error"
    assert module.page_result(_response(999), {}) == "refused"
    assert module.page_result(_response(404), {}) == "gone"
    assert module.page_result(_response(500), {}) == "error"
    assert module.page_result(_response(200, "x", "https://www.linkedin.com/signup/cold-join"), {}) == "login_wall"
    assert module.page_result(_response(200, "x"), {"description": None}) == "empty"


def test_a_refused_page_blocks_linkedin_like_a_refused_search(loaded):
    """The query is blocked (so the tick pauses 6 h), its cards are kept, and nothing more is asked."""
    config, _profile = loaded
    pages = module.LinkedInPages()

    def call(kwargs):
        pages.stopped = "job page answered 429"
        return [{"id": "li-1", "title": "Linux Administrator", "job_url": "https://www.linkedin.com/jobs/view/1", "location": "Warsaw, PL"}]

    outcomes = module._collect_queries("linkedin", ["a", "b"], config, 25, 0, 0, 0, call, lambda _s: None, None, None, pages)
    assert [item.status for item in outcomes] == ["blocked", "skipped"]
    assert "429" in outcomes[0].error and outcomes[0].fetched == 1


def test_a_page_without_text_is_opened_once_more_and_brings_it_back(loaded, linkedin, monkeypatch):
    config, _profile = loaded
    config.sources.linkedin.detail_delay_seconds = 0
    linkedin.answers["8"] = _response(200, TEXT)
    monkeypatch.setattr(module, "_call_scrape", lambda kwargs: [])  # the search finds nothing new
    stored = {"id": "li-8", "site": "linkedin", "job_url": "https://www.linkedin.com/jobs/view/8", "title": "SOC Analyst",
              "company": "Talan", "location": "Warsaw, Mazowieckie, Poland"}
    pages = module.LinkedInPages()
    outcomes = module.collect_jobspy(
        "linkedin", ["soc analyst"], config, sleeper=lambda _s: None, pages=pages,
        retry_pages=[{"source_id": "li-8", "title": "SOC Analyst", "raw": stored}],
    )
    retry = outcomes[-1]
    assert retry.query == module.RETRY_QUERY and retry.status == "ok"
    assert [job.source_id for job in retry.jobs] == ["li-8"] and "Linux administration" in retry.jobs[0].description
    assert retry.jobs[0].company == "Talan" and pages.retry_ids == {"li-8"} and pages.recovered == 1


def _job(conn, source_id, title, *, text=None, seen=NOW):
    raw = RawJob(source="linkedin", source_id=source_id, url=f"https://www.linkedin.com/jobs/view/{source_id[3:]}", title=title,
                 company="Acme", city="Warszawa", description=text,
                 raw={"id": source_id, "job_url": f"https://www.linkedin.com/jobs/view/{source_id[3:]}", "title": title})
    upsert_job(conn, raw, city="Warszawa", posting_lang="en", description_sha=description_sha(text), dedupe_key=source_id,
               seen_at=seen.isoformat())


def _page(conn, source_id, result, tries, last_try):
    conn.execute("INSERT INTO linkedin_pages VALUES (?, ?, ?, ?)", (source_id, result, tries, last_try.isoformat()))


def test_which_pages_get_one_more_try(tmp_path):
    jobs, _tracker = migrate(tmp_path)
    conn = connect(jobs)
    _job(conn, "li-1", "Linux Administrator")  # opened before 1.15.0, came back empty
    _job(conn, "li-2", "Payments Support Specialist")  # never opened: no role family
    _job(conn, "li-3", "Senior Linux Engineer")  # never opened: capped title
    _job(conn, "li-4", "NOC Engineer", text="Monitoring shifts")  # has its text
    _job(conn, "li-5", "Network Administrator", seen=NOW - timedelta(days=9))  # too old
    _job(conn, "li-6", "Linux Administrator")
    _page(conn, "li-6", "empty", 2, NOW - timedelta(days=1))  # tried twice already
    _job(conn, "li-7", "System Administrator")
    _page(conn, "li-7", "refused", 1, NOW - timedelta(hours=3))
    _job(conn, "li-8", "Linux Administrator")
    _page(conn, "li-8", "empty", 1, NOW + timedelta(minutes=50))  # 10 minutes before the check: a later run
    _job(conn, "li-9", "NOC Specialist")
    _page(conn, "li-9", "gone", 1, NOW - timedelta(days=1))  # the post is gone
    _job(conn, "li-10", "Frontend Developer", seen=NOW + timedelta(hours=1))  # newest, but the web track (D)
    _job(conn, "li-11", "SOC Analyst")
    conn.execute("UPDATE jobs SET canonical_id = 'other' WHERE source_id = 'li-11'")  # a copy: its text is not scored
    picked = linkedin_retry_pages(conn, now=NOW + timedelta(hours=1), limit=5)
    assert title_stage("Frontend Developer") == "D"
    assert sorted(item["source_id"] for item in picked[:2]) == ["li-1", "li-7"] and picked[2]["source_id"] == "li-10"
    assert len(picked) == 3
    assert all(item["raw"]["job_url"].startswith("https://www.linkedin.com/jobs/view/") for item in picked)
    assert len(linkedin_retry_pages(conn, now=NOW, limit=1)) == 1


def test_each_linkedin_run_is_kept_with_its_ip_fingerprint(tmp_path):
    jobs, _tracker = migrate(tmp_path)
    conn = connect(jobs)

    def run(run_id, ip, blocked, results=None, retried=(), at=NOW):
        pages = module.LinkedInPages(searches=3, ip_fingerprint=ip, results=dict(results or {}), retry_ids=set(retried))
        return record_linkedin_run(conn, run_id, pages, blocked, now=at)

    assert run("r1", "aaa", False, {"li-1": "ok", "li-2": "empty"}) is None  # nothing to compare with
    assert run("r2", "bbb", False, {"li-2": "empty"}, at=NOW + timedelta(hours=2)) is True
    assert run("r3", "bbb", True, {"li-3": "refused"}, retried={"li-3"}, at=NOW + timedelta(hours=4)) is False
    assert run("r4", None, True, at=NOW + timedelta(hours=6)) is None  # no fingerprint: unknown
    row = conn.execute("SELECT * FROM linkedin_runs WHERE run_id = 'r3'").fetchone()
    assert (row["ip_fingerprint"], row["ip_changed"], row["blocked"], row["searches"], row["refused"], row["retried"]) == ("bbb", 0, 1, 3, 1, 1)
    tries = {r["source_id"]: (r["result"], r["tries"]) for r in conn.execute("SELECT * FROM linkedin_pages")}
    assert tries == {"li-1": ("ok", 1), "li-2": ("empty", 2), "li-3": ("refused", 2)}  # li-3: a retry of a pre-1.15.0 page


def test_the_ip_fingerprint_is_stable_keyed_and_never_the_ip(tmp_path):
    first = ip_fingerprint(tmp_path, lambda: "203.0.113.7")
    assert first == ip_fingerprint(tmp_path, lambda: "203.0.113.7") and len(first) == 10
    assert first != ip_fingerprint(tmp_path, lambda: "203.0.113.8")
    # Hex only, so never the address (checking for "203" failed by chance when the hex held it).
    assert all(char in "0123456789abcdef" for char in first) and ip_fingerprint(tmp_path, lambda: None) is None
    salt = tmp_path / "ip.salt"
    assert stat.S_IMODE(salt.stat().st_mode) == 0o600
    salt.write_text("another key", encoding="utf-8")  # another machine's key gives another value
    assert ip_fingerprint(tmp_path, lambda: "203.0.113.7") != first
    trace = "fl=1\nh=www.cloudflare.com\nip=203.0.113.7\nloc=US\n"
    assert public_ip(lambda _url, _timeout: trace) == "203.0.113.7"
    assert public_ip(lambda _url, _timeout: (_ for _ in ()).throw(OSError("down"))) is None


def test_a_run_keeps_its_linkedin_numbers_and_a_retried_page_fills_the_text_in(loaded, monkeypatch):
    import jobradar.pipeline.run as run
    from jobradar.sources.base import QueryOutcome

    config, profile = loaded

    def card(text=None):
        return RawJob(source="linkedin", source_id="li-8", url="https://www.linkedin.com/jobs/view/8", title="SOC Analyst",
                      company="Talan", city="Warszawa", country="PL", description=text,
                      raw={"id": "li-8", "job_url": "https://www.linkedin.com/jobs/view/8", "title": "SOC Analyst"})

    def first(name, queries, config, conn, stop_check, pages=None):  # the page came back empty
        pages.searches, pages.ip_fingerprint, pages.results["li-8"] = 3, "aaa", module.PAGE_EMPTY
        return [QueryOutcome(query=queries[0], jobs=[card()])]

    def second(name, queries, config, conn, stop_check, pages=None):  # opened once more, with text
        pages.searches, pages.ip_fingerprint, pages.results["li-8"], pages.recovered = 3, "bbb", module.PAGE_OK, 1
        pages.retry_ids.add("li-8")
        return [QueryOutcome(query=queries[0]), QueryOutcome(query=module.RETRY_QUERY, jobs=[card("SIEM monitoring, Linux, incident triage.")])]

    for collect in (first, second):
        monkeypatch.setattr(run, "_default_collect", collect)
        assert run.execute(config, profile, sources=["linkedin"], no_llm=True, country_lookup=lambda: "US") == 0
    conn = connect(config.data_dir / "jobradar.db")
    assert "SIEM" in conn.execute("SELECT description FROM jobs WHERE source_id = 'li-8'").fetchone()["description"]
    kept = [tuple(row) for row in conn.execute("SELECT ip_fingerprint, ip_changed, retried, recovered FROM linkedin_runs ORDER BY at")]
    assert kept == [("aaa", None, 0, 0), ("bbb", 1, 1, 1)]
    assert tuple(conn.execute("SELECT result, tries FROM linkedin_pages WHERE source_id = 'li-8'").fetchone()) == ("ok", 2)
    retry = conn.execute("SELECT fetched, new, status FROM source_runs WHERE query = ?", (module.RETRY_QUERY,)).fetchone()
    assert tuple(retry) == (1, 0, "ok")


def test_a_refused_search_stops_the_retries_too(loaded, linkedin, monkeypatch):
    """10-18 17:30: the second search page got a 429 and three retry pages were still opened."""
    import logging

    config, _profile = loaded
    linkedin.answers["8"] = _response(200, TEXT)

    def refused_search(kwargs):
        logging.getLogger("JobSpy:LinkedIn").error("LinkedIn response status code 429")
        return []

    monkeypatch.setattr(module, "_call_scrape", refused_search)
    pages = module.LinkedInPages()
    stored = {"id": "li-8", "job_url": "https://www.linkedin.com/jobs/view/8", "title": "SOC Analyst"}
    outcomes = module.collect_jobspy(
        "linkedin", ["soc analyst"], config, sleeper=lambda _s: None, pages=pages,
        retry_pages=[{"source_id": "li-8", "title": "SOC Analyst", "raw": stored}],
    )
    assert [item.query for item in outcomes] == ["soc analyst"] and outcomes[0].status == "blocked"
    assert linkedin.urls == [] and pages.stopped == "search answered 429" and not pages.retry_ids
