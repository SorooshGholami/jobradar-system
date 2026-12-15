from __future__ import annotations

from datetime import datetime, timezone

import httpx

from jobradar.pipeline.normalize import city_is_kept, dedupe_key, detect_language
from jobradar.pipeline.rules import apply_rules
from jobradar.pipeline.scoring import score_job, should_skip_llm
from jobradar.sources.eestekhdam import (
    collect_eestekhdam,
    item_to_raw,
    parse_gov_calendar,
    parse_gov_date_window,
)
from jobradar.sources.iranestekhdam import (
    collect_iranestekhdam,
    extract_detail_description,
    parse_category_cards,
    parse_jalali_date,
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


def test_known_ir_sightings_do_not_wipe_stored_description(loaded):
    config, _profile = loaded
    cat_html = """
    <ul>
      <li class="search-post-item">
        <a class="d-flex w-100" data-id="999" href="https://iranestekhdam.ir/ad-999">
          <strong class="detail title">کارشناس شبکه</strong>
          <span class="detail">شرکت نمونه</span>
          <span class="detail">شیراز</span>
        </a>
      </li>
    </ul>
    """
    with httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(200, text=cat_html))) as client:
        config.sources.iranestekhdam.delay_seconds = 0
        outcomes = collect_iranestekhdam(
            ["IR:استخدام-کارشناس-شبکه"], config, client=client, known_ids={"999"}, sleeper=lambda _: None
        )
    assert outcomes[0].jobs[0].description == ""

    search_payload = {
        "ok": True,
        "data": [
            {
                "id": 2001,
                "uuid": "known1",
                "title": "استخدام مهندس شبکه در شیراز",
                "provinces": ["فارس"],
                "expired": False,
                "url": "/kknown1-net",
                "positions": ["متخصص شبکه"],
            }
        ],
    }
    with httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(201, json=search_payload))) as client:
        config.sources.eestekhdam.delay_seconds = 0
        outcomes = collect_eestekhdam(
            ["IR:e-estekhdam-it"], config, client=client, known_ids={"known1"}, sleeper=lambda _: None
        )
    assert outcomes[0].jobs[0].description == ""


def test_gov_bank_parsers_and_ir_scoring(loaded):
    config, profile = loaded
    now = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
    assert parse_jalali_date("تاریخ بروزرسانی: ۱۴۰۵/۰۹/۲۴") == "2026-12-15T00:00:00+00:00"
    start_iso, end_date = parse_gov_date_window("۲۴ الی ۲۸ آذر ۱۴۰۵")
    assert start_iso == "2026-12-15T00:00:00+00:00" and end_date == "2026-12-19"

    gov_html = """
    <div class="archive-post-box mb-3">
      <div class="right">
        <h2>استخدام بانک رفاه کارگران</h2>
        <div class="content"><ul><li><span>تاریخ بروزرسانی:</span><span>۱۴۰۵/۰۹/۲۴</span></li></ul></div>
        <div class="description"><div><span>استان تهران</span><span>استان فارس</span></div></div>
      </div>
      <div class="details text-center">
        <strong>در حال ثبت نام</strong>
        <a href="https://iranestekhdam.ir/bank-refah">مشاهده جزئیات</a>
      </div>
    </div>
    <div class="archive-post-box mb-3">
      <div class="right">
        <h2>استخدام منقضی</h2>
        <div class="content"><ul><li><span>تاریخ بروزرسانی:</span><span>۱۴۰۵/۰۹/۰۱</span></li></ul></div>
      </div>
      <div class="details text-center">
        <strong>نتایج اعلام شد</strong>
        <a href="https://iranestekhdam.ir/old-exam">مشاهده جزئیات</a>
      </div>
    </div>
    """
    cards = parse_category_cards(gov_html, "https://iranestekhdam.ir", now=now)
    assert len(cards) == 1
    assert cards[0]["title"] == "استخدام بانک رفاه کارگران"
    assert cards[0]["city"] == "سراسری"
    assert cards[0]["gov_exam"] is True

    cal_html = """
    <div>ثبت نام</div>
    <table>
      <tbody>
        <tr>
          <td><a href="https://www.e-estekhdam.com/?p=1709975">شرکت برق استان فارس</a></td>
          <td>۲۴ الی ۲۸ آذر ۱۴۰۵</td>
          <td></td>
          <td>۱۰ دی ۱۴۰۵</td>
        </tr>
      </tbody>
    </table>
    <div>اعلام نتایج</div>
    <table>
      <tbody>
        <tr><td><a href="https://www.e-estekhdam.com/?p=999">آزمون قدیمی</a></td></tr>
      </tbody>
    </table>
    """
    entries = parse_gov_calendar(cal_html, "https://www.e-estekhdam.com")
    assert len(entries) == 1
    assert entries[0]["source_id"] == "gov-1709975"
    assert entries[0]["city"] == "فارس"
    assert entries[0]["expires_at"] == "2026-12-19"

    # Gov/bank exam always surfaces above 50 even if LLM returns stage="none" or low skill_match.
    rules = apply_rules(
        title="استخدام بانک رفاه کارگران",
        description="آزمون استخدامی بانک رفاه کارگران جهت تکمیل کادر شعب و فناوری اطلاعات در سراسر کشور. " * 4,
        posting_lang="fa",
        profile=profile,
        extra_text="آزمون استخدامی استخدام دولتی استخدام بانک",
        country="IR",
    )
    assert rules["gov_bank_exam"] is True
    assert rules["stage"] == "B"
    assert should_skip_llm(rules, 10, config.scoring.llm_skip_below_rules_score) is False
    score, breakdown = score_job(rules, {"stage": "none", "skill_match_pct": 25, "degree_required": "required"}, "fa", config.scoring)
    assert breakdown["degree"] == 0
    assert breakdown["thin_description"] == 0
    assert score >= 60

    # Normal 350-char Persian private IT post should NOT get -15 thin_description or -10 degree penalty.
    it_rules = apply_rules(
        title="استخدام مهندس شبکه در شیراز",
        description=("تسلط بر شبکه، لینوکس، میکروتیک، فایروال و مانیتورینگ. مدرک کارشناسی کامپیوتر الزامی است. " * 4),
        posting_lang="fa",
        profile=profile,
        country="IR",
    )
    it_score, it_bd = score_job(it_rules, {"stage": "B", "skill_match_pct": 60, "degree_required": "required"}, "fa", config.scoring)
    assert it_bd["thin_description"] == 0
    assert it_bd["degree"] == 0
    assert it_score == 70

    # Extra IR IT titles match their stage and non-IT gov exams (behorzi/janitorial) are excluded.
    for title, expected_stage in (
        ("کارشناس تست نفوذ", "B"),
        ("Database Administrator (DBA)", "A"),
        ("استخدام مسئول شبکه", "B"),
        ("استخدام مسئول آی تی", "C"),
        ("Cloud Support Technician", "A"),
        ("کارشناس استقرار نرم افزار", "A"),
    ):
        r = apply_rules(title=title, description="شرح شغل فناوری اطلاعات و شبکه " * 10, posting_lang="fa", profile=profile, country="IR")
        assert r["stage"] == expected_stage, title

    excluded_gov = apply_rules(
        title="آزمون بهورزی",
        description="آزمون استخدامی بهورزی سراسری " * 10,
        posting_lang="fa",
        profile=profile,
        extra_text="آزمون استخدامی استخدام دولتی",
        country="IR",
    )
    assert excluded_gov["gov_bank_exam"] is False
    assert excluded_gov["stage"] == "none"
