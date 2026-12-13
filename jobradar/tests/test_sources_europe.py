"""Unit tests for the native European job board collectors: devitjobs, arbeitnow, jobtech, cvee, meetfrank, relocateme, eures."""

from __future__ import annotations

import json
import time

import httpx

from jobradar.sources.arbeitnow import collect_arbeitnow
from jobradar.sources.cvee import collect_cvee, parse_vacancy_detail
from jobradar.sources.devitjobs import collect_devitjobs, parse_rss_descriptions
from jobradar.sources.eures import collect_eures, jv_to_raw
from jobradar.sources.jobtech import collect_jobtech
from jobradar.sources.meetfrank import collect_meetfrank
from jobradar.sources.relocateme import collect_relocateme, extract_job_links, parse_job_posting_ld


def _mock_client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_devitjobs_joins_json_and_rss_and_filters_senior_and_off_domain(loaded):
    config, _profile = loaded
    light = [
        {
            "jobUrl": "Nebius-Junior-Linux-Engineer",
            "name": "Junior Linux Administrator",
            "company": "Nebius",
            "actualCity": "Amsterdam",
            "workplace": "hybrid",
            "expLevel": "Junior",
            "hasVisaSponsorship": "Yes",
            "annualSalaryFrom": 55000,
            "annualSalaryTo": 70000,
            "technologies": ["Linux", "Docker"],
            "activeFrom": "2026-12-09T10:00:00Z",
            "isPaused": False,
        },
        {
            "jobUrl": "Acme-Senior-SRE",
            "name": "Senior SRE",
            "company": "Acme",
            "actualCity": "Amsterdam",
            "expLevel": "Senior",
            "isPaused": False,
        },
        {
            "jobUrl": "Acme-No-Visa-Default",
            "name": "Linux System Administrator",
            "company": "Acme NL",
            "actualCity": "Utrecht",
            "expLevel": "Regular",
            "hasVisaSponsorship": "No",
            "technologies": ["Linux", "Nginx"],
            "isPaused": False,
        },
        {
            "jobUrl": "Acme-Java-Dev",
            "name": "Java Developer",
            "company": "Acme",
            "actualCity": "Rotterdam",
            "expLevel": "Regular",
            "isPaused": False,
        },
    ]
    rss = """<rss><channel>
    <item>
      <title><![CDATA[Junior Linux Administrator @ Nebius]]></title>
      <link>https://devitjobs.nl/jobs/Nebius-Junior-Linux-Engineer?utm_source=our_rss_feed&amp;utm_medium=our_rss_feed</link>
      <description><![CDATA[<p>Run Debian servers and monitoring.</p>]]></description>
      <pubDate>Wed, 09 Dec 2026 10:00:00 GMT</pubDate>
    </item>
    </channel></rss>"""

    parsed = parse_rss_descriptions(rss)
    assert "Nebius-Junior-Linux-Engineer" in parsed
    assert "Debian servers" in parsed["Nebius-Junior-Linux-Engineer"][0]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/jobsLight"):
            return httpx.Response(200, json=light)
        if request.url.path.endswith("/rss"):
            return httpx.Response(200, text=rss)
        return httpx.Response(404)

    with _mock_client(handler) as client:
        outcomes = collect_devitjobs(["NL:devitjobs.nl"], config, sleeper=lambda _s: None, client=client)
    assert outcomes[0].status == "ok"
    assert len(outcomes[0].jobs) == 2
    job = outcomes[0].jobs[0]
    assert job.source == "devitjobs"
    assert job.source_id == "nl-Nebius-Junior-Linux-Engineer"
    assert job.country == "NL" and job.city == "Amsterdam"
    assert job.salary_min == 55000 and job.salary_currency == "EUR"
    assert "Debian servers" in job.description
    assert "Visa sponsorship: Yes" in job.description
    # Unfilled site default "No" must not inject "Visa sponsorship: No" (causes false -40s).
    default_job = outcomes[0].jobs[1]
    assert "Visa sponsorship: No" not in (default_job.description or "")


def test_arbeitnow_filters_relevant_roles_and_countries(loaded):
    config, _profile = loaded
    config.locations.countries = ["PL", "NL", "DE", "EE", "SE"]
    payload = {
        "data": [
            {
                "slug": "de-linux-1",
                "company_name": "Cloud GmbH",
                "title": "Linux System Administrator (m/w/d)",
                "description": "<p>Linux, Bash, Nginx in Berlin.</p>",
                "remote": False,
                "url": "https://www.arbeitnow.com/jobs/companies/cloud/de-linux-1",
                "tags": ["IT"],
                "job_types": ["full time"],
                "location": "Berlin, Germany",
                "created_at": 1796800000,
            },
            {
                "slug": "uk-linux-2",
                "company_name": "UK Corp",
                "title": "Linux System Administrator",
                "description": "<p>London office.</p>",
                "remote": False,
                "url": "https://www.arbeitnow.com/jobs/uk-linux-2",
                "location": "London, United Kingdom",
                "created_at": 1796800000,
            },
            {
                "slug": "de-sales-3",
                "company_name": "Sales GmbH",
                "title": "Account Executive",
                "description": "<p>Selling SaaS.</p>",
                "remote": False,
                "url": "https://www.arbeitnow.com/jobs/de-sales-3",
                "location": "Munich",
                "created_at": 1796800000,
            },
        ],
        "links": {"next": None},
    }

    with _mock_client(lambda req: httpx.Response(200, json=payload)) as client:
        outcomes = collect_arbeitnow(["DE:arbeitnow"], config, sleeper=lambda _s: None, client=client)
    assert outcomes[0].status == "ok"
    assert [j.source_id for j in outcomes[0].jobs] == ["de-linux-1"]
    assert outcomes[0].jobs[0].country == "DE"
    assert outcomes[0].jobs[0].city == "Berlin"


def test_jobtech_sweden_maps_hits_and_handles_429(loaded):
    config, _profile = loaded
    payload = {
        "hits": [
            {
                "id": "31820956",
                "headline": "Linux Administrator",
                "webpage_url": "https://arbetsformedlingen.se/platsbanken/annonser/31820956",
                "employer": {"name": "Nordic Infra AB"},
                "workplace_address": {"municipality": "Stockholm", "region": "Stockholms län"},
                "description": {"text": "Manage Linux servers and network monitoring."},
                "employment_type": {"label": "Permanent"},
                "publication_date": "2026-12-09T08:00:00",
                "application_deadline": "2027-01-05T23:59:59",
                "occupation": {"label": "Systemadministratör"},
            },
            {
                "id": "99999999",
                "headline": "Senior Linux Architect",
                "employer": {"name": "Big Corp"},
            },
        ]
    }
    with _mock_client(lambda req: httpx.Response(200, json=payload)) as client:
        outcomes = collect_jobtech(["SE:linux administrator"], config, sleeper=lambda _s: None, client=client)
    assert outcomes[0].status == "ok"
    assert len(outcomes[0].jobs) == 1
    job = outcomes[0].jobs[0]
    assert job.country == "SE" and job.city == "Stockholm"
    assert job.raw["expires_at"] == "2027-01-05T23:59:59"

    with _mock_client(lambda req: httpx.Response(429, text="rate limit")) as client:
        blocked = collect_jobtech(["SE:q1", "SE:q2"], config, sleeper=lambda _s: None, client=client)
    assert [o.status for o in blocked] == ["blocked", "skipped"]


def test_cvee_estonia_parses_next_data_and_skips_known(loaded):
    config, _profile = loaded
    search_payload = {
        "total": 2,
        "vacancies": [
            {
                "id": 1686681,
                "positionTitle": "Linux System Administrator",
                "employerName": "Tallinna Lennujaam AS",
                "countryId": 1,
                "townId": 312,
                "publishDate": "2026-12-08T10:00:00Z",
                "expirationDate": "2026-12-20T23:59:59Z",
                "salaryFrom": 3200,
                "salaryTo": 4000,
                "remoteWorkType": "HYBRID",
                "languages": ["en"],
            },
            {
                "id": 1686682,
                "positionTitle": "Head of Sales",
                "employerName": "Sales OÜ",
                "countryId": 1,
                "townId": 312,
            },
        ],
    }
    next_data = {
        "props": {
            "pageProps": {
                "locations": {"towns": [{"id": 312, "name": "Tallinn"}]},
                "vacancy": {
                    "1686681": {
                        "details": {
                            "standardDetails": [
                                {"title": "Responsibilities", "content": "<p>Operate Linux servers and Nginx.</p>"}
                            ]
                        }
                    }
                },
            }
        }
    }
    detail_html = f'<html><head><script id="__NEXT_DATA__" type="application/json">{json.dumps(next_data)}</script></head></html>'
    desc, towns = parse_vacancy_detail(detail_html, "1686681")
    assert "Operate Linux servers" in desc and towns["312"] == "Tallinn"

    detail_calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "vacancy-search-service" in str(request.url):
            return httpx.Response(200, json=search_payload)
        detail_calls.append(str(request.url))
        return httpx.Response(200, text=detail_html)

    with _mock_client(handler) as client:
        outcomes = collect_cvee(["EE:cv.ee"], config, sleeper=lambda _s: None, client=client)
    assert outcomes[0].status == "ok" and len(outcomes[0].jobs) == 1
    job = outcomes[0].jobs[0]
    assert job.country == "EE" and job.city == "Tallinn" and job.work_mode_raw == "hybrid"
    assert job.salary_min == 3200 and job.salary_currency == "EUR" and job.salary_period == "month"
    assert len(detail_calls) == 1

    # Known id skips detail fetch.
    detail_calls.clear()
    with _mock_client(handler) as client:
        collect_cvee(["EE:cv.ee"], config, known_ids={"1686681"}, sleeper=lambda _s: None, client=client)
    assert detail_calls == []


def test_meetfrank_collects_and_filters_senior_only(loaded):
    config, _profile = loaded
    payload = {
        "jobs": [
            {
                "id": "mf1",
                "title": "Infrastructure Engineer",
                "company": "Bolt",
                "location": "Tallinn, Tartu",
                "remote": {"type": "HYBRID"},
                "salary": {"min": 42000, "max": 58000, "currency": "EUR", "period": "year"},
                "seniorities": ["Junior", "Mid-level"],
                "skills": ["Linux", "Docker"],
                "employmentType": "full-time",
                "applyUrl": "https://meetfrank.com/jobs/bolt/infra-1",
                "publishedAt": "2026-12-09T04:00:00Z",
                "description": "Manage Linux infrastructure in Tallinn.",
            },
            {
                "id": "mf2",
                "title": "Infrastructure Engineer",
                "company": "Other",
                "seniorities": ["Senior", "Lead"],
                "description": "Senior only.",
            },
        ],
        "hasMore": False,
    }
    with _mock_client(lambda req: httpx.Response(200, json=payload)) as client:
        outcomes = collect_meetfrank(["EE:meetfrank"], config, sleeper=lambda _s: None, client=client)
    assert outcomes[0].status == "ok"
    assert [j.source_id for j in outcomes[0].jobs] == ["mf1"]
    job = outcomes[0].jobs[0]
    assert job.country == "EE" and job.city == "Tallinn" and job.work_mode_raw == "hybrid"
    assert job.salary_min == 42000 and job.salary_period == "year"


def test_relocateme_parses_json_ld_and_skips_senior_urls(loaded):
    config, _profile = loaded
    list_html = """<html><body>
    <a href="/netherlands/amsterdam/acme/junior-linux-engineer-101">Linux</a>
    <a href="/netherlands/amsterdam/acme/senior-lead-architect-102">Senior</a>
    </body></html>"""
    links = extract_job_links(list_html, "netherlands", "https://relocate.me")
    assert len(links) == 2

    ld = {
        "@type": "JobPosting",
        "title": "Junior Linux Engineer",
        "hiringOrganization": {"name": "Acme NL"},
        "jobLocation": {"address": {"addressLocality": "Amsterdam", "addressCountry": "Netherlands"}},
        "datePosted": "2026-12-09",
        "employmentType": "FULL_TIME",
        "description": "<p>Manage Linux servers and Docker containers in Amsterdam.</p>",
    }
    detail_html = f'<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head></html>'
    assert parse_job_posting_ld(detail_html)["title"] == "Junior Linux Engineer"

    opened = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "/international-jobs/" in request.url.path:
            return httpx.Response(200, text=list_html)
        opened.append(request.url.path)
        return httpx.Response(200, text=detail_html)

    with _mock_client(handler) as client:
        outcomes = collect_relocateme(["NL:relocate.me"], config, sleeper=lambda _s: None, client=client)
    assert outcomes[0].status == "ok"
    assert opened == ["/netherlands/amsterdam/acme/junior-linux-engineer-101"]
    assert len(outcomes[0].jobs) == 1
    job = outcomes[0].jobs[0]
    assert job.source == "relocateme" and job.country == "NL" and job.city == "Amsterdam"
    assert "Visa sponsorship and relocation support" in job.description


def test_eures_maps_jvs_nuts_cities_and_filters_old_and_senior(loaded):
    config, _profile = loaded
    config.locations.countries = ["PL", "NL", "DE", "EE", "SE"]
    now_ms = int(time.time() * 1000)
    old_ms = now_ms - 60 * 86400 * 1000
    payload = {
        "jvs": [
            {
                "id": "eures-nl-101",
                "title": "Linux Systems Administrator",
                "description": "Manage Debian and Docker infrastructure in Amsterdam.",
                "employer": {"name": "Dutch Cloud B.V."},
                "locationMap": {"nl": ["NL32B"]},
                "positionScheduleCodes": ["fulltime"],
                "availableLanguages": ["en", "nl"],
                "creationDate": now_ms - 3600 * 1000,
                "lastModificationDate": now_ms - 1800 * 1000,
            },
            {
                "id": "eures-nl-old",
                "title": "Junior DevOps Engineer",
                "description": "Old posting beyond retention window.",
                "employer": {"name": "Old Corp"},
                "locationMap": {"nl": ["NL32B"]},
                "creationDate": old_ms,
                "lastModificationDate": old_ms,
            },
            {
                "id": "eures-nl-senior",
                "title": "Senior Infrastructure Architect",
                "description": "Excluded senior title.",
                "employer": {"name": "Big Corp"},
                "creationDate": now_ms,
            },
            {
                "id": "eures-nl-off",
                "title": "Account Executive",
                "description": "Excluded non-infra title.",
                "employer": {"name": "Sales Corp"},
                "creationDate": now_ms,
            },
        ]
    }
    de_job = jv_to_raw(
        {
            "id": "eures-de-202",
            "title": "Junior Linux Engineer",
            "description": "Linux servers in Berlin.",
            "employer": {"name": "Berlin GmbH"},
            "locationMap": {"DE": ["DE300"]},
            "creationDate": now_ms,
        },
        "DE",
    )
    assert de_job is not None and de_job.country == "DE" and de_job.city == "Berlin"
    ee_job = jv_to_raw(
        {
            "id": "eures-ee-303",
            "title": "Network Engineer",
            "description": "Network operations in Tallinn.",
            "employer": {"name": "Eesti Infra OÜ"},
            "locationMap": {"ee": ["EE001"]},
            "creationDate": now_ms,
        },
        "EE",
    )
    assert ee_job is not None and ee_job.country == "EE" and ee_job.city == "Tallinn"

    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json=payload)

    with _mock_client(handler) as client:
        outcomes = collect_eures(["PL:devops", "NL:linux administrator"], config, sleeper=lambda _s: None, client=client)
    # PL is skipped without making an HTTP call; NL hits EURES and keeps only the fresh junior/mid infra role.
    assert len(calls) == 1
    assert calls[0]["locationCodes"] == ["nl"]
    assert outcomes[0].status == "ok" and outcomes[0].jobs == []
    assert outcomes[1].status == "ok" and len(outcomes[1].jobs) == 1
    job = outcomes[1].jobs[0]
    assert job.source == "eures" and job.source_id == "eures-nl-101"
    assert job.url == "https://europa.eu/eures/portal/jv-se/jv-details/eures-nl-101"
    assert job.country == "NL" and job.city == "Amsterdam" and job.company == "Dutch Cloud B.V."
    assert job.contract_raw == "fulltime"

    with _mock_client(lambda req: httpx.Response(429, text="rate limit")) as client:
        blocked = collect_eures(["NL:devops", "DE:linux"], config, sleeper=lambda _s: None, client=client)
    assert [o.status for o in blocked] == ["blocked", "skipped"]
