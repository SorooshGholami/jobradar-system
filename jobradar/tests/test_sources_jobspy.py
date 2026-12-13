import pandas as pd

from jobradar.sources.jobspy_source import collect_jobspy, row_to_raw_job, split_location


def test_location_split_and_row_mapping():
    assert split_location("Kraków, Małopolskie, Poland")[0] == "Kraków"
    assert split_location("Poland") == (None, "PL")
    job = row_to_raw_job(
        {
            "id": "abc123",
            "title": "Linux Administrator",
            "company": "Acme",
            "location": "Kraków, Poland",
            "job_url": "https://www.indeed.com/viewjob?jk=abc123",
            "description": "Linux and bash",
            "date_posted": "2026-10-01",
            "min_amount": 8000,
            "max_amount": 12000,
            "currency": "PLN",
            "interval": "monthly",
            "is_remote": False,
            "job_type": "fulltime",
        },
        "indeed",
    )
    assert job.source_id == "abc123"
    assert job.city == "Kraków"
    assert job.country == "PL"
    assert job.salary_period == "month"


def test_indeed_query_is_unquoted_and_linkedin_fetches_descriptions(loaded):
    config, _profile = loaded
    seen = []

    def scraper(kwargs):
        seen.append(kwargs)
        return pd.DataFrame(
            [
                {
                    "id": "1",
                    "site": kwargs["site_name"][0],
                    "title": "NOC Engineer",
                    "company": "Acme",
                    "location": "Warsaw, Poland",
                    "job_url": "https://example.test/jobs/view/1",
                    "description": "Monitoring and linux",
                    "is_remote": False,
                }
            ]
        )

    indeed = collect_jobspy("indeed", ["linux administrator"], config, scraper=scraper, sleeper=lambda _s: None)
    linkedin = collect_jobspy("linkedin", ["noc engineer"], config, scraper=scraper, sleeper=lambda _s: None)
    assert seen[0]["search_term"] == "linux administrator -senior"
    assert '"' not in seen[0]["search_term"]
    assert seen[0]["country_indeed"] == "Poland"
    assert seen[0]["description_format"] == "markdown"
    assert seen[1]["fetch_description"] is True
    assert indeed[0].jobs[0].city == "Warsaw"
    assert linkedin[0].status == "ok"


def test_blocked_query_stops_the_source(loaded):
    config, _profile = loaded

    def scraper(_kwargs):
        error = RuntimeError("HTTP 429 too many requests")
        error.status_code = 429
        raise error

    outcomes = collect_jobspy("indeed", ["one", "two"], config, scraper=scraper, sleeper=lambda _s: None)
    assert [item.status for item in outcomes] == ["blocked", "skipped"]


def test_a_logged_429_marks_the_query_blocked_and_keeps_its_jobs(loaded):
    """JobSpy logs "LinkedIn response status code 429" and returns what it had (seen live 2026-10-07)."""
    import logging

    config, _profile = loaded
    config.sources.linkedin.block_waits = 0  # no wait: the source stops at once
    calls = []

    def scraper(kwargs):
        calls.append(kwargs["search_term"])
        logging.getLogger("JobSpy:LinkedIn").error("LinkedIn response status code 429")
        return pd.DataFrame([{
            "id": "7", "title": "NOC Engineer", "company": "Acme", "location": "Kraków, Poland",
            "job_url": "https://example.test/jobs/view/7", "description": "noc", "is_remote": False,
        }])

    outcomes = collect_jobspy("linkedin", ["one", "two", "three"], config, scraper=scraper, sleeper=lambda _s: None)
    assert [item.status for item in outcomes] == ["blocked", "skipped", "skipped"]
    assert calls == ["one"]  # no more requests after the 429
    assert outcomes[0].fetched == 1 and "429" in outcomes[0].error
    # Other logged errors mark the query, the source goes on; the handler is removed afterwards.
    def failing(kwargs):
        logging.getLogger("JobSpy:Indeed").error("Indeed response status code 500")
        return pd.DataFrame([])

    outcomes = collect_jobspy("indeed", ["a", "b"], config, scraper=failing, sleeper=lambda _s: None)
    assert [item.status for item in outcomes] == ["error", "error"]
    assert not any(type(h).__name__ == "_ErrorCollector" for h in logging.getLogger("JobSpy:Indeed").handlers)


def test_nan_values_are_stored_as_null():
    import json
    import math

    job = row_to_raw_job({"id": "1", "title": "Admin", "job_url": "https://example.test/1", "min_amount": math.nan, "emails": None}, "indeed")
    assert job.raw["min_amount"] is None
    json.dumps(job.raw, allow_nan=False)  # raises on NaN


def test_jobspy_still_prints_a_429_on_a_linkedin_only_run(loaded, monkeypatch, capfd):
    """JobSpy adds its console handler only to a logger with no handlers. A LinkedIn-only run (the
    retry) attached the error collector before JobSpy was imported, so the 429 line never reached
    scheduler.log (seen 2026-10-11)."""
    import logging
    import sys

    import jobradar.sources.jobspy_source as module

    config, _profile = loaded
    for name in [name for name in sys.modules if name == "jobspy" or name.startswith("jobspy.")]:
        monkeypatch.delitem(sys.modules, name)  # as in a fresh process
    monkeypatch.setattr(logging.getLogger("JobSpy:LinkedIn"), "handlers", [])

    def first_call(kwargs):
        import jobspy  # noqa: F401  (the real call imports JobSpy here)

        logging.getLogger("JobSpy:LinkedIn").error("LinkedIn response status code 429")
        return []

    monkeypatch.setattr(module, "_call_scrape", first_call)
    outcomes = module.collect_jobspy("linkedin", ["noc engineer"], config)
    assert outcomes[0].status == "blocked"
    assert "LinkedIn response status code 429" in capfd.readouterr().err


def test_linkedin_job_pages_are_paced(loaded, monkeypatch):
    """JobSpy opens the job page of every search result back to back; LinkedIn answered 429
    after 20-45 such requests and opened again minutes later (2026-10-11)."""
    from jobspy.linkedin import LinkedIn

    import jobradar.sources.jobspy_source as module

    config, _profile = loaded
    config.sources.linkedin.detail_delay_seconds = 3
    pages, waits = [], []
    monkeypatch.setattr(LinkedIn, "_fetch_details", lambda self, job_id: pages.append(job_id) or {})

    def scrape(kwargs):  # stands in for scrape_jobs: the LinkedIn scraper opens two job pages
        LinkedIn._fetch_details(None, "1")
        LinkedIn._fetch_details(None, "2")
        return []

    monkeypatch.setattr(module, "_call_scrape", scrape)
    module.collect_jobspy("linkedin", ["noc engineer"], config, sleeper=waits.append)
    assert pages == ["1", "2"]
    assert len(waits) == 2 and all(3 <= wait <= 4.5 for wait in waits)
    LinkedIn._fetch_details(None, "3")  # outside a run: JobSpy is left as it was
    assert len(waits) == 2


def test_linkedin_pages_of_known_jobs_are_not_opened(loaded, monkeypatch):
    """119 of the 200 LinkedIn job pages opened on 2026-10-12 were jobs already stored: they cost
    requests (and LinkedIn's rate limit) for nothing."""
    from jobspy.linkedin import LinkedIn

    import jobradar.sources.jobspy_source as module

    config, _profile = loaded
    config.sources.linkedin.detail_delay_seconds = 1
    pages, waits = [], []
    monkeypatch.setattr(LinkedIn, "_fetch_details", lambda self, job_id: pages.append(job_id) or {"description": "text"})
    seen = {}

    def scrape(kwargs):  # job 1 is stored already; job 2 comes up in both searches
        seen[kwargs["search_term"]] = [LinkedIn._fetch_details(None, job_id) for job_id in ("1", "2")]
        return []

    monkeypatch.setattr(module, "_call_scrape", scrape)
    module.collect_jobspy("linkedin", ["noc engineer", "network engineer"], config, sleeper=waits.append, known_ids={"li-1"})
    assert pages == ["2"] and len(waits) == 1
    assert list(seen.values())[0] == [{}, {"description": "text"}]  # {} = a card without details, as JobSpy has it
    assert list(seen.values())[1] == [{}, {}]


def test_linkedin_looks_back_to_each_querys_last_collection(loaded, tmp_path):
    """12 of 47 queries a run: each one comes every ~4 days, so a fixed 48 h look-back missed the
    days in between (2026-10-12)."""
    from datetime import datetime, timedelta, timezone

    from jobradar.db import connect, migrate
    from jobradar.pipeline.run import LINKEDIN_MAX_LOOKBACK_HOURS, linkedin_lookback

    config, _profile = loaded
    now = datetime(2026, 10, 12, 6, 0, tzinfo=timezone.utc)
    jobs, _tracker = migrate(tmp_path)
    conn = connect(jobs, wal=True)
    for run_id, days, query in (("r1", 4, "noc engineer"), ("r2", 1, "network engineer"), ("r3", 30, "cloud engineer")):
        started = (now - timedelta(days=days)).isoformat()
        conn.execute("INSERT INTO runs (run_id, started_at, finished_at, trigger, status) VALUES (?, ?, ?, 'scheduler', 'ok')", (run_id, started, started))
        conn.execute("INSERT INTO source_runs (run_id, source, query, fetched, new, status) VALUES (?, 'linkedin', ?, 25, 5, 'ok')", (run_id, query))
    hours = linkedin_lookback(conn, config, ["noc engineer", "network engineer", "cloud engineer", "it administrator"], now=now)
    assert hours == {
        "noc engineer": 4 * 24 + 2,
        "network engineer": config.run.hours_old,  # never less than run.hours_old
        "cloud engineer": LINKEDIN_MAX_LOOKBACK_HOURS,
        "it administrator": LINKEDIN_MAX_LOOKBACK_HOURS,  # never collected
    }
    conn.close()
    sent = []

    def scraper(kwargs):
        sent.append((kwargs["search_term"], kwargs["hours_old"]))
        return []

    collect_jobspy("linkedin", ["noc engineer", "other"], config, scraper=scraper, sleeper=lambda _s: None, hours_old_for={"noc engineer": 98})
    assert sent == [("noc engineer", 98), ("other", config.run.hours_old)]


def _linkedin_429():
    import logging

    logging.getLogger("JobSpy:LinkedIn").error("LinkedIn response status code 429")


def test_linkedin_waits_after_a_429_and_goes_on(loaded):
    """LinkedIn's 429s on 2026-10-11 lifted within 4-11 minutes, so a run waits and carries on
    instead of dropping LinkedIn for the day."""
    config, _profile = loaded
    config.sources.linkedin.block_wait_seconds = 600
    config.sources.linkedin.block_waits = 2
    calls, waits = [], []

    def scraper(kwargs):
        calls.append(kwargs["search_term"])
        if kwargs["search_term"] == "one":
            _linkedin_429()
        return pd.DataFrame([])

    outcomes = collect_jobspy("linkedin", ["one", "two", "three"], config, scraper=scraper, sleeper=waits.append)
    assert [item.status for item in outcomes] == ["blocked", "ok", "ok"]
    assert calls == ["one", "two", "three"]
    assert sum(waits) == 600  # delay_seconds is 0 in tests: every wait here is the block wait


def test_linkedin_gives_up_after_its_waits_and_stop_ends_a_wait(loaded):
    config, _profile = loaded
    config.sources.linkedin.block_wait_seconds = 600
    config.sources.linkedin.block_waits = 2

    def blocked(kwargs):
        _linkedin_429()
        return pd.DataFrame([])

    outcomes = collect_jobspy("linkedin", ["a", "b", "c", "d"], config, scraper=blocked, sleeper=lambda _s: None)
    assert [item.status for item in outcomes] == ["blocked", "blocked", "blocked", "skipped"]
    # Stop pressed during a wait: the rest is skipped as stopped, without sitting out the wait.
    waits = []
    outcomes = collect_jobspy(
        "linkedin", ["a", "b"], config, scraper=blocked, sleeper=waits.append, stop_flag=lambda: len(waits) >= 2
    )
    assert [item.status for item in outcomes] == ["blocked", "skipped"]
    assert outcomes[1].error == "stopped" and sum(waits) < 600


def test_linkedin_pages_of_senior_and_lead_titles_are_not_opened(loaded, monkeypatch):
    """Scoring caps them at 30 anyway; every page skipped is a request LinkedIn does not count."""
    from bs4 import BeautifulSoup
    from jobspy.linkedin import LinkedIn

    import jobradar.sources.jobspy_source as module

    config, _profile = loaded
    pages = []
    monkeypatch.setattr(LinkedIn, "_fetch_details", lambda self, job_id: pages.append(job_id) or {"description": "text"})
    monkeypatch.setattr(LinkedIn, "_process_job", lambda self, card, job_id: LinkedIn._fetch_details(self, job_id))

    def card(title):
        return BeautifulSoup(f'<div><h3 class="base-search-card__title">{title}</h3></div>', "html.parser")

    def scrape(kwargs):
        for job_id, title in (("1", "Senior Linux Engineer"), ("2", "Junior NOC Engineer"), ("3", "Team Lead Infrastructure")):
            LinkedIn._process_job(None, card(title), job_id)
        return []

    monkeypatch.setattr(module, "_call_scrape", scrape)
    module.collect_jobspy("linkedin", ["noc engineer"], config, sleeper=lambda _s: None)
    assert pages == ["2"]


def test_jobspy_gets_no_user_agent(loaded):
    """1.2.0 ignored user_agent and each site sent its own headers; 1.3.0 would send it instead,
    so it is not passed and what LinkedIn and Indeed see stays as it was (2026-10-19)."""
    config, _profile = loaded
    sent = []
    for source in ("linkedin", "indeed"):
        collect_jobspy(source, ["noc engineer"], config, scraper=lambda kwargs: sent.append(kwargs) or [], sleeper=lambda _s: None)
    assert len(sent) == 2 and not any("user_agent" in kwargs for kwargs in sent)


def test_jobspy_still_has_what_jobradar_hooks_into():
    """1.3.0 renamed _get_job_details and dropped an argument of _process_job: the pacing would
    have failed at the start of every LinkedIn collection. A JobSpy that changes them fails here."""
    import inspect

    from jobspy.linkedin import LinkedIn
    from jobspy.model import ScraperInput

    assert list(inspect.signature(LinkedIn._fetch_details).parameters) == ["self", "job_id"]
    assert list(inspect.signature(LinkedIn._process_job).parameters) == ["self", "job_card", "job_id"]
    assert {"description_format", "fetch_description"} <= set(ScraperInput.model_fields)
