"""Tests for multi-country config, normalization, scoring, query planning, and panel filters."""

from __future__ import annotations

import pandas as pd

from jobradar.config import format_country_query, parse_country_query
from jobradar.pipeline.llm import build_user_prompt
from jobradar.pipeline.normalize import dedupe_key, detect_language, norm_key_part
from jobradar.pipeline.rules import apply_rules
from jobradar.pipeline.run import _queries_for
from jobradar.pipeline.scoring import score_job, should_skip_llm
from jobradar.sources.hexjobs import collect_hexjobs
from jobradar.sources.jobspy_source import collect_jobspy, row_to_raw_job, split_location
from jobradar_panel.layout import flags
from jobradar_panel.store import filter_jobs


def test_country_query_tagging_preserves_default_country():
    assert format_country_query("PL", "linux administrator") == "linux administrator"
    assert format_country_query("DE", "linux administrator") == "DE:linux administrator"
    assert parse_country_query("linux administrator") == ("PL", "linux administrator")
    assert parse_country_query("NL:network engineer") == ("NL", "network engineer")
    assert parse_country_query("EE:devops engineer") == ("EE", "devops engineer")


def test_detect_language_supports_de_nl_sv_et():
    de = "Wir suchen einen Systemadministrator für unser Team und die Server in Berlin mit Erfahrung."
    nl = "Wij zoeken een systeembeheerder voor het beheer van de servers en het netwerk bij ons team."
    sv = "Vi söker en systemadministratör som har erfarenhet av Linux och vill arbeta med vårt team på plats."
    et = "Meie meeskond otsib süsteemiadministraatorit ja sul on hea kogemus või tahe õppida ning töö sobib."
    assert detect_language(de) == "de"
    assert detect_language(nl) == "nl"
    assert detect_language(sv) == "sv"
    assert detect_language(et) == "et"


def test_dedupe_key_separates_countries_and_keeps_poland_compatible():
    # Poland keys stay unchanged (no prefix).
    assert dedupe_key("Amazon", "Linux Administrator", "Warszawa", "PL") == "amazon|linux administrator"
    assert dedupe_key("Amazon", "Linux Administrator", "Warszawa") == "amazon|linux administrator"
    # Non-PL countries carry their country prefix so DE and NL roles never collide.
    de = dedupe_key("Amazon GmbH", "Linux Administrator", "Berlin", "DE")
    nl = dedupe_key("Amazon B.V.", "Linux Administrator", "Amsterdam", "NL")
    nl_other_city = dedupe_key("Amazon Netherlands", "Linux Administrator", "Rotterdam", "NL")
    assert de == "de|amazon|linux administrator"
    assert nl == "nl|amazon|linux administrator"
    assert nl == nl_other_city
    assert de != nl
    assert norm_key_part("Tallinna Lennujaam OÜ") == "tallinna lennujaam"
    assert norm_key_part("Nordic Tech AB") == "nordic tech"


def test_multicountry_rules_and_scoring_penalize_local_languages(loaded):
    config, profile = loaded
    scoring = config.scoring
    # German-written post gets implied local language penalty (-30).
    de_rules = apply_rules(
        title="Systemadministrator Linux",
        description="Wir betreiben Linux, Nginx, Bash und Zabbix im Büro vor Ort in Berlin.",
        posting_lang="de",
        profile=profile,
    )
    assert de_rules["stage"] == "A"
    assert de_rules["implied_local_language"] == "german"
    score_de, bd_de = score_job(de_rules, None, "de", scoring)
    assert bd_de["other_language"] == scoring.polish["implied_by_language"]
    assert any("german implied" in p["label"] for p in bd_de["parts"])

    # English post explicitly requiring fluent Dutch gets -40 and skips LLM.
    nl_req = apply_rules(
        title="Linux Engineer",
        description="We run Linux and Docker in Amsterdam. Fluent Dutch is required for client calls.",
        posting_lang="en",
        profile=profile,
    )
    assert nl_req["other_languages_text"] == ["dutch"]
    score_nl, bd_nl = score_job(nl_req, None, "en", scoring)
    assert bd_nl["other_language"] == scoring.other_language_required
    assert should_skip_llm(nl_req, score_nl, scoring.llm_skip_below_rules_score)
    assert score_de < 80

    # English post where Dutch is nice to have gets no penalty, plus visa signal works for Kennismigrant.
    nl_ok = apply_rules(
        title="Linux Engineer",
        description="Hybrid in Amsterdam with Linux, Bash, Python. Recognised sponsor for Kennismigrant visa. Dutch is a plus.",
        posting_lang="en",
        profile=profile,
    )
    assert nl_ok["other_languages_text"] == []
    assert nl_ok["foreigners_signal"] is True
    assert nl_ok["no_sponsorship"] is False
    _, bd_ok = score_job(nl_ok, None, "en", scoring)
    assert bd_ok["other_language"] == 0
    assert bd_ok["foreigners_signal"] == scoring.foreigners_signal

    # Refusal in Germany / Netherlands / Sweden.
    refused = apply_rules(
        title="Linux Engineer",
        description="You must already be eligible to work in Germany. Visa sponsorship: No.",
        posting_lang="en",
        profile=profile,
    )
    assert refused["no_sponsorship"] is True
    assert refused["foreigners_signal"] is False


def test_llm_prompt_includes_country_when_given():
    prompt = build_user_prompt("candidate: {}", "Linux Admin", "Nebius", "Amsterdam", ["devitjobs.nl"], "Linux", country="Netherlands")
    assert "Country: Netherlands" in prompt
    assert "outside Poland" in prompt


def test_jobspy_multicountry_location_and_fallback(loaded):
    config, _profile = loaded
    assert split_location("Amsterdam, NH, Netherlands") == ("Amsterdam", "NL")
    assert split_location("Berlin, Germany") == ("Berlin", "DE")
    assert split_location("Stockholm, Sweden") == ("Stockholm", "SE")
    assert split_location("Tallinn, Estonia") == ("Tallinn", "EE")

    seen = []

    def scraper(kwargs):
        seen.append(kwargs)
        return pd.DataFrame(
            [
                {
                    "id": "nl1",
                    "site": kwargs["site_name"][0],
                    "title": "Linux Engineer",
                    "company": "Nebius",
                    "location": "Amsterdam",  # no country suffix -> default_country fills NL
                    "job_url": "https://nl.indeed.com/viewjob?jk=nl1",
                    "description": "Linux ops",
                    "is_remote": False,
                }
            ]
        )

    outcomes = collect_jobspy("indeed", ["NL:linux administrator", "DE:noc engineer"], config, scraper=scraper, sleeper=lambda _s: None)
    assert seen[0]["location"] == "Netherlands" and seen[0]["country_indeed"] == "Netherlands"
    assert seen[0]["search_term"] == "linux administrator -senior"
    assert seen[1]["location"] == "Germany" and seen[1]["country_indeed"] == "Germany"
    assert outcomes[0].query == "NL:linux administrator"
    assert outcomes[0].jobs[0].country == "NL"
    assert row_to_raw_job({"id": "1", "title": "Admin", "job_url": "https://x/1", "location": "Tallinn"}, "linkedin", default_country="EE").country == "EE"


def test_hexjobs_multicountry_sends_de_without_poland_cities(loaded):
    import json

    config, _profile = loaded

    class MultiClient:
        def __init__(self):
            self.calls = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def call_tool(self, name, arguments=None):
            self.calls.append((name, arguments or {}))

            def block(payload):
                return type("R", (), {"is_error": False, "content": [type("B", (), {"text": json.dumps(payload)})()]})()

            if name == "available_experience_levels":
                return block({"experience_levels": [{"name": "JUNIOR"}, {"name": "MID"}]})
            if name == "search":
                cc = arguments["country"]
                return block({"offers": [{"slug": f"{cc.lower()}-1", "title": "Linux Admin", "country": cc, "url": f"https://hexjobs.com/{cc}"}]})
            if name == "offer":
                slug = arguments["slug"]
                cc = slug.split("-")[0].upper()
                return block({"slug": slug, "title": "Linux Admin", "country": cc, "url": f"https://hexjobs.com/{cc}", "description": "Linux", "found": True})
            raise AssertionError(name)

    client = MultiClient()
    outcomes = collect_hexjobs(["linux administrator", "DE:linux administrator"], config, sleeper=lambda _s: None, session_factory=lambda: client)
    searches = [args for name, args in client.calls if name == "search"]
    assert searches[0]["country"] == "PL" and searches[0]["cities"] == config.locations.target_cities
    assert searches[1]["country"] == "DE" and "cities" not in searches[1]
    assert outcomes[0].jobs[0].country == "PL"
    assert outcomes[1].jobs[0].country == "DE"


def test_query_planner_across_five_countries(loaded):
    config, _profile = loaded
    config.locations.countries = ["PL", "NL", "DE", "EE", "SE"]
    config.sources.linkedin.max_queries_per_run = 5

    indeed_qs = _queries_for("indeed", config)
    assert any(q.startswith("NL:") for q in indeed_qs)
    assert any(q.startswith("DE:") for q in indeed_qs)
    assert any(q.startswith("SE:") for q in indeed_qs)
    assert not any(q.startswith("EE:") for q in indeed_qs)  # Indeed has no Estonia site
    # Polish queries are never sent to non-PL countries.
    assert not any(q.startswith("DE:administrator systemów") for q in indeed_qs)

    # LinkedIn interleaves all 5 countries so the first 5 queries hit all 5 countries.
    li_qs = _queries_for("linkedin", config)
    countries = [parse_country_query(q)[0] for q in li_qs]
    assert countries == ["PL", "NL", "DE", "EE", "SE"]

    assert _queries_for("devitjobs", config) == ["NL:devitjobs.nl", "DE:germantechjobs.de"]
    assert _queries_for("arbeitnow", config) == ["DE:arbeitnow"]
    assert _queries_for("cvee", config) == ["EE:cv.ee"]
    assert all(q.startswith("SE:") for q in _queries_for("jobtech", config))
    assert _queries_for("meetfrank", config) == ["meetfrank", "NL:meetfrank", "DE:meetfrank", "EE:meetfrank", "SE:meetfrank"]


def test_panel_country_filter_and_local_language_flags():
    jobs = [
        {"id": "1", "title": "Linux Admin", "company": "A", "country": "NL", "score": 80, "status": "new", "sources": [{"source": "devitjobs"}]},
        {"id": "2", "title": "Linux Admin", "company": "B", "country": "DE", "score": 80, "status": "new", "sources": [{"source": "arbeitnow"}]},
        {"id": "3", "title": "Linux Admin", "company": "C", "country": "EE", "score": 80, "status": "new", "sources": [{"source": "cvee"}]},
    ]
    assert [j["id"] for j in filter_jobs(jobs, country="NL")] == ["1"]
    assert [j["id"] for j in filter_jobs(jobs, country="ee")] == ["3"]
    assert len(filter_jobs(jobs, country="")) == 3

    de_post = {"rules": {"implied_local_language": "german"}, "llm": None, "analysis_status": "llm"}
    assert ("German post", "flag amber") in flags(de_post)
    nl_req = {"rules": {"other_languages_text": ["dutch"]}, "llm": None, "analysis_status": "llm"}
    assert ("Dutch required", "flag rose") in flags(nl_req)

    lang_jobs = [
        {"id": "en-ok", "title": "Linux", "company": "A", "country": "NL", "posting_lang": "en", "score": 80, "status": "new", "rules": {"polish": "not_required"}, "llm": {}},
        {"id": "en-de-req", "title": "Linux", "company": "B", "country": "DE", "posting_lang": "en", "score": 80, "status": "new", "rules": {"other_languages_text": ["german"]}, "llm": {}},
        {"id": "de-post", "title": "Linux", "company": "C", "country": "DE", "posting_lang": "de", "score": 80, "status": "new", "rules": {"implied_local_language": "german"}, "llm": {}},
    ]
    assert [j["id"] for j in filter_jobs(lang_jobs, language="en_ok")] == ["en-ok"]
    assert [j["id"] for j in filter_jobs(lang_jobs, language="en_post")] == ["en-ok", "en-de-req"]


def test_canonical_prefers_copy_with_description_over_empty_higher_priority(tmp_path):
    from jobradar.db import connect, migrate, upsert_job
    from jobradar.models import RawJob
    from jobradar.pipeline.dedupe import assign_canonical

    jobs_path, _ = migrate(tmp_path)
    conn = connect(jobs_path, wal=True)
    key = dedupe_key("SEB", "IT Security Engineer", "Tallinn", "EE")
    upsert_job(
        conn,
        RawJob(source="cvee", source_id="1", url="https://cv.ee/en/vacancy/1", title="IT Security Engineer", company="SEB", city="Tallinn", country="EE", description=None),
        city="Tallinn", posting_lang="en", description_sha="", dedupe_key=key,
    )
    upsert_job(
        conn,
        RawJob(source="meetfrank", source_id="2", url="https://meetfrank.com/jobs/2", title="IT Security Engineer", company="SEB", city="Tallinn", country="EE", description="Full description for SEB Tallinn."),
        city="Tallinn", posting_lang="en", description_sha="sha2", dedupe_key=key,
    )
    assign_canonical(conn)
    rows = {r["source"]: r for r in conn.execute("SELECT source, canonical_id FROM jobs")}
    assert rows["meetfrank"]["canonical_id"] is None
    assert rows["cvee"]["canonical_id"] is not None
    conn.close()
