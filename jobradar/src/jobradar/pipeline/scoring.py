"""Deterministic score. The LLM never produces the final number."""

from __future__ import annotations

import re

from jobradar.config import ScoringConfig
from jobradar.pipeline.rules import FOREIGNERS_PATTERN, NO_SPONSORSHIP_PATTERN, shift_kind

_STAGES = {"A", "B", "C", "D", "none"}
_POLISH = {"required", "nice_to_have", "not_required", "unknown", "implied_by_language"}
_DEGREE = {"required", "preferred", "no", "unknown"}
_CONTRACT = {"uop", "b2b", "civil", "mixed", "unknown"}
_WORK = {"onsite", "hybrid", "remote", "unknown"}
_SENIORITY = {"trainee", "junior", "mid", "senior", "lead", "unknown"}
# Levels the post itself asks for that get the same cap as an excluded (senior / lead) title.
_CAPPED_SENIORITY = {"senior", "lead"}


def should_skip_llm(rules: dict, rules_score: int, threshold: int) -> bool:
    years = rules.get("years_required")
    local_iran = rules.get("country") == "IR"
    if local_iran and rules.get("gov_bank_exam"):
        return False
    return bool(
        rules.get("title_excluded")
        or rules.get("off_domain")
        # A remote flag from the board alone is not trusted enough to skip; old rules lack the key.
        # Local Iran (IR) roles do not need EU onsite relocation so remote is fine.
        or (not local_iran and rules.get("work_mode") == "remote" and rules.get("remote_in_text", True))
        or rules.get("polish") == "required"
        or bool(rules.get("other_languages_title"))
        or bool(rules.get("other_languages_text"))
        or rules.get("no_sponsorship")
        or (isinstance(years, int) and years >= 5)
        or rules_score < threshold
    )


def merged_fields(rules: dict, llm: dict | None) -> dict:
    """LLM fields replace the matching rules fields when present and valid."""
    view = dict(rules)
    if not llm:
        return view
    stage = llm.get("stage")
    if stage in _STAGES:
        view["stage"] = stage
    family = llm.get("role_family")
    if isinstance(family, str) and family.strip():
        view["role_family"] = family.strip()
    polish = llm.get("polish")
    if polish in _POLISH:
        # A Polish-language posting implies Polish. The LLM may only make that stronger
        # (required / nice_to_have); "unknown" or an unsupported "not_required" does not clear it.
        weaker = polish in ("unknown", "not_required")
        if not (rules.get("polish") == "implied_by_language" and weaker):
            view["polish"] = polish
    degree = llm.get("degree_required")
    if degree in _DEGREE:
        view["degree_required"] = degree
    contract = llm.get("contract")
    if contract in _CONTRACT:
        view["contract"] = contract
    work = llm.get("work_mode")
    if work in _WORK:
        view["work_mode"] = work
    seniority = llm.get("seniority")
    if seniority in _SENIORITY:
        view["seniority"] = seniority
    years = llm.get("years_required")
    if years is None or isinstance(years, int):
        if "years_required" in llm:
            view["years_required"] = years
    if isinstance(llm.get("foreigners_signal"), bool):
        signal = llm["foreigners_signal"]
        evidence = str(llm.get("foreigners_evidence") or "").casefold()
        if signal and not FOREIGNERS_PATTERN.search(evidence):
            # Diversity statements and "international team" are not a foreigner signal.
            signal = bool(rules.get("foreigners_signal"))
        if NO_SPONSORSHIP_PATTERN.search(evidence):
            signal = False  # "visa sponsorship is not available" quoted as evidence
        view["foreigners_signal"] = signal
    if rules.get("no_sponsorship"):
        view["foreigners_signal"] = False
    pct = llm.get("skill_match_pct")
    if isinstance(pct, (int, float)) and 0 <= float(pct) <= 100:
        view["skill_match_pct"] = int(round(float(pct)))
    return view


_WORD = re.compile(r"[^\W\d_]+")


def required_other_languages(rules: dict, llm: dict | None, scoring: ScoringConfig) -> list[str]:
    """Required languages the candidate lacks, other than Polish (scored on its own).

    Sources: language names in the title / explicit text requirements (rules) and LLM
    other_languages with required=true. Names are reduced to their first word, lower case, so
    "German (C1)" equals "german".
    """
    skip = {"polish", "polski"} | {name.casefold() for name in scoring.spoken_languages}
    names = list(rules.get("other_languages_title") or []) + list(rules.get("other_languages_text") or [])
    for item in (llm or {}).get("other_languages") or []:
        if isinstance(item, dict) and item.get("required") is True:
            names.append(str(item.get("language") or ""))
    found: list[str] = []
    for name in names:
        word = _WORD.search(name.casefold())
        if word and word.group(0) not in skip and word.group(0) not in found:
            found.append(word.group(0))
    return found


def shift_of(rules: dict, llm: dict | None) -> str:
    """night, shift or none: from the post text (rules) or the LLM red flags, the stronger wins."""
    flags = " ".join(str(flag) for flag in (llm or {}).get("red_flags") or []).casefold()
    kinds = {rules.get("shift") or "none", shift_kind(flags)}
    if "night" in kinds:
        return "night"
    return "shift" if "shift" in kinds else "none"


def _chip(value: int, text: str) -> str:
    if value > 0:
        return f"+{value} {text}"
    if value < 0:
        return f"−{abs(value)} {text}"
    return text


def _years_band(years: int | None) -> str:
    if years is None or years <= 2:
        return "le2"
    if years == 3:
        return "eq3"
    if years == 4:
        return "eq4"
    return "ge5"


def score_job(
    rules: dict,
    llm: dict | None,
    posting_lang: str | None,
    scoring: ScoringConfig,
    *,
    pending_llm: bool = False,
    company_signal: bool = False,
) -> tuple[int, dict]:
    """pending_llm: the job should get an LLM pass but has not had one yet.
    company_signal: the company states relocation / visa / work permit in another post."""
    view = merged_fields(rules, llm)
    local_iran = rules.get("country") == "IR"
    gov_bank_exam = local_iran and bool(rules.get("gov_bank_exam"))
    base = view.get("skill_match_pct", view.get("skill_match_rules", 0))
    stage = view.get("stage") or "none"
    if gov_bank_exam:
        # All active Iranian government & bank exams stay surfaced in Inbox even when the post
        # covers multiple majors/tracks beyond a single IT role.
        if stage == "none":
            stage = "B"
        base = max(base, 55)
    if stage == "D":
        stage_key = "D_unlocked" if scoring.stage_d_unlocked else "D_locked"
    else:
        stage_key = stage if stage in scoring.stage_bonus else "none"
    stage_points = int(scoring.stage_bonus.get(stage_key, 0))
    years = view.get("years_required")
    years_points = int(scoring.years_penalty[_years_band(years if isinstance(years, int) else None)])
    polish_value = view.get("polish") or "unknown"
    polish_points = int(scoring.polish.get(polish_value, 0))
    contract = view.get("contract")
    if contract == "b2b":
        contract_points = int(scoring.contract["b2b_only"])
    elif contract == "uop":
        contract_points = int(scoring.contract["uop"])
    else:
        contract_points = 0
    remote_points = 0 if local_iran else (int(scoring.remote_only) if view.get("work_mode") == "remote" else 0)
    # Domestic Iranian IT & gov/bank ads almost universally state a university degree; keep the
    # strict degree penalty for EU visa/relocation roles only.
    degree_points = 0 if local_iran else (int(scoring.degree_required) if view.get("degree_required") == "required" else 0)
    foreign_points = 0 if local_iran else (int(scoring.foreigners_signal) if view.get("foreigners_signal") else 0)
    english_points = 0 if local_iran else (int(scoring.english_posting) if posting_lang == "en" else 0)
    other_languages = required_other_languages(rules, llm, scoring)
    implied_local = rules.get("implied_local_language")
    spoken = {name.casefold() for name in scoring.spoken_languages}
    if implied_local and implied_local.casefold() in spoken:
        implied_local = None
    if other_languages:
        other_points = int(scoring.other_language_required)
        other_label = f"{', '.join(other_languages)} required"
    elif implied_local:
        other_points = int(scoring.polish.get("implied_by_language", -30))
        other_label = f"{implied_local} implied"
    else:
        other_points = 0
        other_label = ""
    pending_points = int(scoring.pending_llm) if pending_llm and not llm else 0
    chars = rules.get("description_chars")
    # Persian job descriptions are naturally much shorter than European ones; only penalize
    # genuinely stub/empty Iranian descriptions (< 180 chars) instead of < 1000 chars.
    thin_threshold = min(scoring.thin_description_chars, 180) if local_iran else scoring.thin_description_chars
    thin = isinstance(chars, int) and chars < thin_threshold
    thin_points = int(scoring.thin_description) if thin else 0
    total = base + stage_points + years_points + polish_points + contract_points
    total += remote_points + degree_points + foreign_points + english_points + other_points + pending_points
    # Weaker than a statement in this post, not added on top of one, and never against a refusal.
    no_sponsor = bool(rules.get("no_sponsorship"))
    company_points = (
        int(scoring.company_hires_foreigners) if company_signal and not view.get("foreigners_signal") and not no_sponsor else 0
    )
    no_sponsor_points = int(scoring.no_sponsorship) if no_sponsor else 0
    shift = shift_of(rules, llm)
    shift_points = {"night": int(scoring.night_shift), "shift": int(scoring.shift_work)}.get(shift, 0)
    total += thin_points + company_points + shift_points + no_sponsor_points
    clamped = max(0, min(100, round(total)))
    cap = None
    cap_points = 0
    senior_post = view.get("seniority") in _CAPPED_SENIORITY
    if (not gov_bank_exam) and (rules.get("title_excluded") or rules.get("off_domain") or senior_post) and clamped > scoring.excluded_cap:
        cap = int(scoring.excluded_cap)
        cap_points = cap - clamped  # negative: the points the cap removed
        clamped = cap
    parts = []
    if stage_points:
        parts.append({"key": "stage", "value": stage_points, "label": _chip(stage_points, f"stage {stage}")})
    if years_points:
        shown = "unknown" if not isinstance(years, int) else str(years)
        parts.append({"key": "years", "value": years_points, "label": _chip(years_points, f"years {shown}")})
    if polish_points:
        parts.append({"key": "polish", "value": polish_points, "label": _chip(polish_points, f"polish {polish_value}")})
    if contract_points:
        parts.append({"key": "contract", "value": contract_points, "label": _chip(contract_points, str(contract))})
    if remote_points:
        parts.append({"key": "remote", "value": remote_points, "label": _chip(remote_points, "remote")})
    if degree_points:
        parts.append({"key": "degree", "value": degree_points, "label": _chip(degree_points, "degree")})
    if foreign_points:
        parts.append({"key": "foreigners_signal", "value": foreign_points, "label": _chip(foreign_points, "foreigners")})
    if english_points:
        parts.append({"key": "english_posting", "value": english_points, "label": _chip(english_points, "english posting")})
    if other_points:
        label = _chip(other_points, other_label)
        parts.append({"key": "other_language", "value": other_points, "label": label})
    if pending_points:
        parts.append({"key": "pending_llm", "value": pending_points, "label": _chip(pending_points, "not checked by LLM yet")})
    if thin_points:
        parts.append({"key": "thin_description", "value": thin_points, "label": _chip(thin_points, "short post")})
    if no_sponsor_points:
        parts.append({"key": "no_sponsorship", "value": no_sponsor_points, "label": _chip(no_sponsor_points, "no visa sponsorship")})
    if company_points:
        parts.append({"key": "company_foreigners", "value": company_points, "label": _chip(company_points, "company hires foreigners")})
    if shift_points:
        label = "night shifts" if shift == "night" else "shift work"
        parts.append({"key": "shift", "value": shift_points, "label": _chip(shift_points, label)})
    if cap is not None:
        if rules.get("title_excluded"):
            reason = "excluded title"
        elif rules.get("off_domain"):
            reason = "off-domain title"
        else:
            reason = "senior role in the post"
        parts.append({"key": "cap", "value": cap_points, "label": f"capped at {cap}: {reason}"})
    breakdown = {
        "base": base,
        "stage": stage_points,
        "years": years_points,
        "polish": polish_points,
        "contract": contract_points,
        "remote": remote_points,
        "degree": degree_points,
        "foreigners_signal": foreign_points,
        "english_posting": english_points,
        "other_language": other_points,
        "pending_llm": pending_points,
        "thin_description": thin_points,
        "company_foreigners": company_points,
        "no_sponsorship": no_sponsor_points,
        "shift": shift_points,
        "total_raw": total,
        "cap": cap,
        "score": clamped,
        "parts": parts,
    }
    return clamped, breakdown
