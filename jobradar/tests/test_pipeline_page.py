"""Pipeline page helpers: applications grouped by the week they were sent, and the search."""

from datetime import date

from jobradar_panel.pages.pipeline import matches, week_groups

TODAY = date(2026, 11, 2)  # a Monday


def _job(job_id, applied_at, score=60, title="Linux Admin", company="Acme"):
    return {"id": job_id, "applied_at": applied_at, "score": score, "title": title, "company": company}


def test_groups_newest_week_first_with_friendly_names():
    jobs = [
        _job("a", "2026-10-21", 70),
        _job("b", "2026-11-02"),
        _job("c", "2026-10-27"),
        _job("d", "2026-10-22", 90),
        _job("e", "2026-10-05"),
    ]
    groups = week_groups(jobs, TODAY)
    assert [label for label, _ in groups] == ["This week", "Last week", "Week of 19 Oct", "Week of 5 Oct"]
    assert [job["id"] for job in groups[2][1]] == ["d", "a"]  # newest first in a week


def test_same_day_is_ordered_by_score():
    groups = week_groups([_job("low", "2026-10-21", 55), _job("high", "2026-10-21", 88)], TODAY)
    assert [job["id"] for job in groups[0][1]] == ["high", "low"]


def test_a_week_of_another_year_says_the_year():
    assert week_groups([_job("x", "2025-12-30")], TODAY)[0][0] == "Week of 29 Dec 2025"


def test_applications_without_a_date_come_last():
    groups = week_groups([_job("x", None), _job("y", "2026-10-28")], TODAY)
    assert [label for label, _ in groups] == ["Last week", "No date"]


def test_search_finds_title_or_company_ignoring_case():
    job = _job("x", "2026-10-21", title="Administrator Systemów", company="Comarch S.A.")
    assert matches(job, "comarch")
    assert matches(job, "SYSTEMÓW")
    assert matches(job, "  ")  # empty search: everything
    assert not matches(job, "google")
    assert matches({"id": "y", "title": None, "company": None}, "")
