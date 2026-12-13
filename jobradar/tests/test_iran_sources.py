from __future__ import annotations

from datetime import datetime, timezone

import httpx

from jobradar.pipeline.normalize import city_is_kept, dedupe_key, detect_language
from jobradar.pipeline.rules import apply_rules
from jobradar.pipeline.scoring import score_job, should_skip_llm
from jobradar.sources.eestekhdam import collect_eestekhdam, item_to_raw
from jobradar.sources.iranestekhdam import (
    collect_iranestekhdam,
    extract_detail_description,
    parse_category_cards,
    parse_persian_relative_date,
)
from jobradar_panel.store import filter_jobs


def test_persian_language_dedupe_and_rules_scoring(loaded):
    config, profile = loaded

    fa_text = "استخدام کارشناس شبکه و لینوکس با تسلط به میکروتیک، فایروال، مانیتورینگ و پایتون به صورت دورکاری"
    assert detect_language(fa_text) == "fa"
    assert city_is_kept("شیراز", [], {}, keep_unknown=False) is True

    k1 = dedupe_key("شرکت ابر آروان", "کارشناس شبکه", "تهران", "IR")
    k2 = dedupe_key("شرکت گلرنگ سیستم", "کارشناس لینوکس", "تهران", "IR")
    assert k1.startswith("ir|") and k2.startswith("ir|") and k1 != k2
    # Arabic yeh/kaf normalize to Persian forms so cross-board copies dedupe together.
    assert dedupe_key("شركت ابر آروان", "كارشناس شبكه", "تهران", "IR") == k1

    rules = apply_rules(
        title="استخدام کارشناس شبکه و مدیر سرور",
        description=fa_text,
        posting_lang="fa",
        profile=profile,
        work_mode_raw="remote",
        country="IR",
    )
    assert rules["country"] == "IR"
    assert rules["stage"] in ("A", "B")
    assert rules["polish"] == "not_required"
    assert rules["implied_local_language"] is None
    assert "linux" in rules["matched_skills"] and "networking" in rules["matched_skills"]

    score, breakdown = score_job(rules, None, "fa", config.scoring)
    assert breakdown["remote"] == 0
    assert breakdown["polish"] == 0
    assert score >= 60
    assert should_skip_llm(rules, score, config.scoring.llm_skip_below_rules_score) is False


def test_iranestekhdam_parser_and_collector(loaded):
    config, _profile = loaded
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    assert parse_persian_relative_date("۲ روز پیش", now=now) == "2026-12-08T12:00:00+00:00"
    assert parse_persian_relative_date("۱۱ ساعت پیش", now=now) == "2026-12-10T01:00:00+00:00"

    cat_html = """
    <ul>
      <li class="search-post-item">
        <a class="d-flex w-100" data-id="3141800" href="https://iranestekhdam.ir/ad-1">
          <strong class="detail title">کارشناس شبکه و لینوکس</strong>
          <span class="detail">ابر آروان</span>
          <span class="detail">تهران</span>
          <span class="detail">تمام وقت (حقوق توافقی)</span>
          <span class="date">۲ ساعت پیش</span>
        </a>
      </li>
    </ul>
    """
    det_html = "<html><body><article><h1>کارشناس شبکه</h1><p>تسلط بر Linux و میکروتیک و BGP</p></article></body></html>"
    cards = parse_category_cards(cat_html, "https://iranestekhdam.ir", now=now)
    assert len(cards) == 1 and cards[0]["company"] == "ابر آروان" and cards[0]["city"] == "تهران"
    assert "Linux" in extract_detail_description(det_html)

    def handler(request: httpx.Request) -> httpx.Response:
        if "/category/" in str(request.url):
            return httpx.Response(200, text=cat_html)
        return httpx.Response(200, text=det_html)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        config.sources.iranestekhdam.delay_seconds = 0
        outcomes = collect_iranestekhdam(["IR:استخدام-کارشناس-شبکه"], config, client=client, sleeper=lambda _: None)
    assert len(outcomes) == 1 and outcomes[0].status == "ok" and outcomes[0].fetched == 1
    jobs = outcomes[0].jobs
    assert jobs[0].source == "iranestekhdam" and jobs[0].country == "IR"
    assert "Linux" in jobs[0].description


def test_eestekhdam_collector_and_region_filter(loaded):
    config, _profile = loaded

    search_payload = {
        "ok": True,
        "data": [
            {
                "id": 1001,
                "uuid": "abc12",
                "title": "استخدام کارشناس امنیت اطلاعات و شبکه در شیراز",
                "brand_name": "داده رایانش",
                "provinces": ["فارس"],
                "contract": ["تمام وقت"],
                "expired": False,
                "url": "/kabc12-network-security",
                "positions": ["کارشناس امنیت سایبری"],
                "technologies": ["Linux", "Firewall"],
            },
            {
                "id": 1002,
                "uuid": "exp99",
                "title": "آگهی منقضی شده",
                "expired": True,
            },
        ],
    }
    detail_payload = {
        "ok": True,
        "data": {
            "id": 1001,
            "uuid": "abc12",
            "title": "استخدام کارشناس امنیت اطلاعات و شبکه در شیراز",
            "date": "2026-12-10",
            "validThrough": "2027-02-20",
            "employer": {"name": "داده رایانش"},
            "city": "شیراز",
            "province": "فارس",
            "contract": ["full"],
            "salary": "60 تا 80 میلیون تومان",
            "qualificationParts": [{"title": "مهارت‌ها", "text": "تسلط به Linux و فایروال و SNMP"}],
        },
    }

    assert item_to_raw(search_payload["data"][1], None, "https://www.e-estekhdam.com") is None

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/search-api/search"):
            return httpx.Response(200, json=search_payload)
        if request.url.path.endswith("/search-api/jobs/kabc12"):
            return httpx.Response(200, json=detail_payload)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        config.sources.eestekhdam.delay_seconds = 0
        outcomes = collect_eestekhdam(["IR:e-estekhdam-it"], config, client=client, sleeper=lambda _: None)
    assert len(outcomes) == 1 and outcomes[0].status == "ok" and outcomes[0].fetched == 1
    jobs = outcomes[0].jobs
    assert jobs[0].source == "eestekhdam" and jobs[0].country == "IR" and jobs[0].city == "شیراز"
    assert jobs[0].raw["expires_at"] == "2027-02-20"
    assert "SNMP" in jobs[0].description

    # Region filter separates Europe vs Iran cleanly in Inbox.
    mixed = [
        {"id": "eu1", "country": "DE", "score": 80, "status": "new", "sources": [{"source": "eures"}]},
        {"id": "ir1", "country": "IR", "score": 85, "status": "new", "sources": [{"source": "eestekhdam"}]},
    ]
    assert [r["id"] for r in filter_jobs(mixed, region="europe")] == ["eu1"]
    assert [r["id"] for r in filter_jobs(mixed, region="iran")] == ["ir1"]
    assert {r["id"] for r in filter_jobs(mixed, region="all")} == {"eu1", "ir1"}
    # Explicit country overrides region="europe".
    assert [r["id"] for r in filter_jobs(mixed, region="europe", country="IR")] == ["ir1"]
