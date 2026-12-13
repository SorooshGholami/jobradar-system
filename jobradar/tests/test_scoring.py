from jobradar.config import ScoringConfig
from jobradar.pipeline.scoring import merged_fields, score_job, should_skip_llm

SCORING = ScoringConfig.model_validate(
    {
        "stage_d_unlocked": False,
        "stage_bonus": {"A": 10, "B": 5, "C": 0, "D_unlocked": 0, "D_locked": -10, "none": -30},
        "years_penalty": {"le2": 0, "eq3": -10, "eq4": -25, "ge5": -40},
        "polish": {"required": -40, "nice_to_have": -5, "implied_by_language": -15, "not_required": 0, "unknown": 0},
        "contract": {"b2b_only": -25, "uop": 5},
        "remote_only": -30,
        "degree_required": -10,
        "foreigners_signal": 15,
        "english_posting": 10,
        "llm_skip_below_rules_score": 35,
        "excluded_cap": 30,
    }
)


def _rules(**overrides):
    base = {
        "stage": "A",
        "skill_match_rules": 70,
        "years_required": 3,
        "polish": "nice_to_have",
        "contract": "uop",
        "work_mode": "hybrid",
        "degree_required": "required",
        "foreigners_signal": True,
        "title_excluded": False,
        "off_domain": False,
    }
    base.update(overrides)
    return base


def test_worked_example_and_clamps():
    score, breakdown = score_job(_rules(), None, "en", SCORING)
    # 70 + 10 - 10 - 5 + 5 + 0 - 10 + 15 + 10 = 85
    assert score == 85
    assert breakdown["base"] == 70
    assert breakdown["stage"] == 10
    assert breakdown["years"] == -10
    assert any(part["label"].startswith("−10 years") for part in breakdown["parts"])

    high, _ = score_job(_rules(skill_match_rules=90, years_required=1, polish="unknown", degree_required="no"), None, "en", SCORING)
    assert high == 100

    low, _ = score_job(
        _rules(stage="none", skill_match_rules=0, years_required=6, polish="required", contract="b2b", work_mode="remote", foreigners_signal=False),
        None,
        "pl",
        SCORING,
    )
    assert low == 0

    locked, _ = score_job(_rules(stage="D", skill_match_rules=50, years_required=None, polish="unknown", contract="unknown", degree_required="unknown", foreigners_signal=False), None, "pl", SCORING)
    assert locked == 40  # 50 - 10
    unlocked_cfg = SCORING.model_copy(update={"stage_d_unlocked": True})
    unlocked, _ = score_job(_rules(stage="D", skill_match_rules=50, years_required=None, polish="unknown", contract="unknown", degree_required="unknown", foreigners_signal=False), None, "pl", unlocked_cfg)
    assert unlocked == 50


def test_llm_replaces_fields_and_prefilter():
    score, breakdown = score_job(_rules(), {"skill_match_pct": 40, "stage": "B", "polish": "not_a_value"}, "en", SCORING)
    assert breakdown["base"] == 40
    assert breakdown["stage"] == 5
    assert score == 50  # 40+5-10-5+5-10+15+10
    assert should_skip_llm(_rules(title_excluded=True), 90, 35)
    assert should_skip_llm(_rules(work_mode="remote"), 90, 35)
    assert should_skip_llm(_rules(work_mode="remote", remote_in_text=True), 90, 35)
    # Remote only from the board flag (Indeed is_remote): the LLM decides.
    assert not should_skip_llm(_rules(work_mode="remote", remote_in_text=False), 90, 35)
    assert should_skip_llm(_rules(polish="required"), 90, 35)
    assert should_skip_llm(_rules(years_required=5), 90, 35)
    assert should_skip_llm(_rules(), 34, 35)
    assert not should_skip_llm(_rules(), 35, 35)


def test_excluded_and_off_domain_titles_are_capped():
    strong = {"skill_match_rules": 100, "years_required": None, "polish": "unknown", "degree_required": "no"}
    uncapped, _ = score_job(_rules(**strong), None, "en", SCORING)
    assert uncapped == 100

    senior, breakdown = score_job(_rules(**strong, title_excluded=True), None, "en", SCORING)
    assert senior == 30
    assert breakdown["score"] == 30
    assert breakdown["cap"] == 30
    cap_part = next(part for part in breakdown["parts"] if part["key"] == "cap")
    assert cap_part["value"] == -70  # shown as a penalty in the panel
    assert cap_part["label"] == "capped at 30: excluded title"

    off, _ = score_job(_rules(**strong, off_domain=True), None, "en", SCORING)
    assert off == 30

    # The cap only lowers a score, it never raises one.
    weak, weak_breakdown = score_job(_rules(stage="none", skill_match_rules=20, title_excluded=True), None, "pl", SCORING)
    assert weak < 30
    assert weak_breakdown["cap"] is None
    assert not any(part["key"] == "cap" for part in weak_breakdown["parts"])

    # LLM fields never lift the cap.
    with_llm, _ = score_job(_rules(**strong, title_excluded=True), {"skill_match_pct": 100, "stage": "A"}, "en", SCORING)
    assert with_llm == 30


def test_a_senior_role_stated_in_the_post_is_capped_like_a_senior_title():
    """"We are looking for a Senior Technical Support Engineer" under the title "Technical Support
    Engineer" scored 70-80 (Avenga, 2026-10-11): the title rule never saw it."""
    strong = {"skill_match_rules": 100, "years_required": None, "polish": "unknown", "degree_required": "no"}
    for level in ("senior", "lead"):
        score, breakdown = score_job(_rules(**strong), {"skill_match_pct": 90, "seniority": level}, "en", SCORING)
        assert score == 30
        assert next(part for part in breakdown["parts"] if part["key"] == "cap")["label"] == "capped at 30: senior role in the post"
    for level in ("junior", "mid", "unknown", "not_a_value"):
        score, _ = score_job(_rules(**strong), {"skill_match_pct": 90, "seniority": level}, "en", SCORING)
        assert score > 30
    assert merged_fields(_rules(), {"seniority": "lead"})["seniority"] == "lead"


def test_cap_defaults_to_30_when_missing_from_config():
    raw = SCORING.model_dump()
    raw.pop("excluded_cap")
    assert ScoringConfig.model_validate(raw).excluded_cap == 30


def _plain(**overrides):
    base = {"skill_match_rules": 70, "years_required": None, "polish": "unknown", "degree_required": "no",
            "contract": "unknown", "foreigners_signal": False}
    base.update(overrides)
    return _rules(**base)


def _langs(*items):
    return {"other_languages": [{"language": name, "level": "B2", "required": required} for name, required in items]}


def test_required_third_language_is_penalised():
    plain, _ = score_job(_plain(), None, "en", SCORING)
    assert plain == 90  # 70 + 10 stage A + 10 english posting

    german, breakdown = score_job(_plain(), _langs(("German", True)), "en", SCORING)
    assert german == 50
    assert breakdown["other_language"] == -40
    part = next(p for p in breakdown["parts"] if p["key"] == "other_language")
    assert part["label"] == "−40 german required"

    # Not required, or a language the candidate speaks, or Polish (scored on its own): no penalty.
    for llm in (_langs(("German", False)), _langs(("English", True)), _langs(("Persian", True)), _langs(("Polish", True))):
        score, extra = score_job(_plain(), llm, "en", SCORING)
        assert score == 90, llm
        assert extra["other_language"] == 0


def test_third_language_from_the_title_and_no_double_count():
    by_title, breakdown = score_job(_plain(other_languages_title=["german"]), None, "en", SCORING)
    assert by_title == 50
    both, _ = score_job(_plain(other_languages_title=["german"]), _langs(("German (C1)", True)), "en", SCORING)
    assert both == 50  # one penalty, even with two sources and two spellings
    two, two_breakdown = score_job(_plain(), _langs(("German", True), ("French", True)), "en", SCORING)
    assert two == 50  # one penalty per job, both names in the label
    assert "german" in two_breakdown["parts"][-1]["label"] and "french" in two_breakdown["parts"][-1]["label"]


def test_third_language_config_defaults():
    raw = SCORING.model_dump()
    raw.pop("other_language_required", None)
    raw.pop("spoken_languages", None)
    cfg = ScoringConfig.model_validate(raw)
    assert cfg.other_language_required == -40
    assert [name.casefold() for name in cfg.spoken_languages] == ["english", "persian"]


def test_llm_foreigners_signal_needs_real_evidence():
    rules = _plain(foreigners_signal=False)
    vague = {"foreigners_signal": True, "foreigners_evidence": "We are a truly international team of 20 nationalities."}
    score, breakdown = score_job(rules, vague, "en", SCORING)
    assert breakdown["foreigners_signal"] == 0
    assert score == 90

    real = {"foreigners_signal": True, "foreigners_evidence": "We offer visa support and relocation help."}
    _score, breakdown = score_job(rules, real, "en", SCORING)
    assert breakdown["foreigners_signal"] == 15

    # Rules already found a foreigner signal in the post: an empty LLM quote does not remove it.
    _score, breakdown = score_job(_plain(foreigners_signal=True), {"foreigners_signal": True, "foreigners_evidence": ""}, "en", SCORING)
    assert breakdown["foreigners_signal"] == 15
    # An explicit LLM "false" still wins.
    _score, breakdown = score_job(_plain(foreigners_signal=True), {"foreigners_signal": False}, "en", SCORING)
    assert breakdown["foreigners_signal"] == 0


def test_llm_cannot_clear_polish_implied_by_a_polish_posting():
    rules = _plain(polish="implied_by_language")
    for llm_value in ("unknown", "not_required"):
        _score, breakdown = score_job(rules, {"polish": llm_value}, "pl", SCORING)
        assert breakdown["polish"] == -15, llm_value
    # A stronger LLM finding still applies.
    _score, breakdown = score_job(rules, {"polish": "required"}, "pl", SCORING)
    assert breakdown["polish"] == -40
    _score, breakdown = score_job(rules, {"polish": "nice_to_have"}, "pl", SCORING)
    assert breakdown["polish"] == -5
    # An English posting where rules found nothing: the LLM value is used as before.
    _score, breakdown = score_job(_plain(polish="unknown"), {"polish": "not_required"}, "en", SCORING)
    assert breakdown["polish"] == 0


def test_short_posts_get_a_penalty():
    plain, _ = score_job(_plain(), None, "en", SCORING)
    short, breakdown = score_job(_plain() | {"description_chars": 674}, None, "en", SCORING)
    assert short == plain - 15
    assert breakdown["thin_description"] == -15
    assert breakdown["parts"][-1]["label"] == "−15 short post"
    full, breakdown = score_job(_plain() | {"description_chars": 1000}, None, "en", SCORING)
    assert full == plain and breakdown["thin_description"] == 0
    # Rules stored before the field existed are not penalised.
    assert score_job(_plain(), {"stage": "A"}, "en", SCORING)[1]["thin_description"] == 0


def test_jobs_waiting_for_the_llm_get_a_small_penalty():
    plain, _ = score_job(_plain(), None, "en", SCORING)
    pending, breakdown = score_job(_plain(), None, "en", SCORING, pending_llm=True)
    assert pending == plain - 10
    assert breakdown["pending_llm"] == -10
    assert breakdown["parts"][-1]["label"] == "−10 not checked by LLM yet"
    # Once an LLM result exists the flag does nothing.
    _score, breakdown = score_job(_plain(), {"stage": "A"}, "en", SCORING, pending_llm=True)
    assert breakdown["pending_llm"] == 0
    assert ScoringConfig.model_validate({k: v for k, v in SCORING.model_dump().items() if k != "pending_llm"}).pending_llm == -10


def test_company_signal_and_shift_points():
    plain, _ = score_job(_plain(), None, "en", SCORING)
    company, breakdown = score_job(_plain(), None, "en", SCORING, company_signal=True)
    assert company == plain + 10 and breakdown["parts"][-1]["label"] == "+10 company hires foreigners"
    # Not on top of a statement in the post itself.
    own, _ = score_job(_plain(foreigners_signal=True), None, "en", SCORING)
    both, _ = score_job(_plain(foreigners_signal=True), None, "en", SCORING, company_signal=True)
    assert own == both
    shift, breakdown = score_job(_plain(shift="shift"), None, "en", SCORING)
    assert shift == plain - 5 and breakdown["shift"] == -5
    night, _ = score_job(_plain(shift="shift"), {"red_flags": ["Night shift requirement"]}, "en", SCORING)
    assert night == plain - 10
    _score, breakdown = score_job(_plain(), {"red_flags": ["24/7 rotational shifts including nights"]}, "en", SCORING)
    assert breakdown["shift"] == -5
    off = SCORING.model_copy(update={"shift_work": 0, "night_shift": 0})
    assert score_job(_plain(shift="night"), None, "en", off)[0] == plain


def test_no_sponsorship_penalty_overrides_llm_and_company_signal():
    plain, _ = score_job(_plain(), None, "en", SCORING)
    refused, breakdown = score_job(_plain(no_sponsorship=True), None, "en", SCORING, company_signal=True)
    assert refused == plain - 40
    assert breakdown["company_foreigners"] == 0
    assert "−40 no visa sponsorship" in [part["label"] for part in breakdown["parts"]]
    # The LLM quoting the refusal as "evidence" does not make it a foreigner signal.
    llm = {"foreigners_signal": True, "foreigners_evidence": "Visa sponsorship is not available for this position."}
    assert merged_fields(_plain(), llm)["foreigners_signal"] is False
    assert merged_fields(_plain(no_sponsorship=True), {"foreigners_signal": True, "foreigners_evidence": "relocation package"})["foreigners_signal"] is False
    assert should_skip_llm(_plain(no_sponsorship=True), 90, 35)
