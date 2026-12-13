"""Dataclasses shared by collectors and the pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class RawJob:
    source: str
    source_id: str
    url: str
    title: str
    company: str | None = None
    city: str | None = None
    country: str | None = None
    location_raw: str | None = None
    work_mode_raw: str | None = None
    contract_raw: str | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    posted_at: str | None = None
    description: str | None = None
    tags: list[str] = field(default_factory=list)
    raw: dict = field(default_factory=dict)


@dataclass
class Job:
    id: str
    source: str
    source_id: str
    url: str
    title: str
    company: str | None
    city: str | None
    country: str | None
    location_raw: str | None
    work_mode_raw: str | None
    contract_raw: str | None
    salary_min: float | None
    salary_max: float | None
    salary_currency: str | None
    salary_period: str | None
    posted_at: str | None
    first_seen_at: str
    last_seen_at: str
    description: str | None
    description_sha: str | None
    posting_lang: str | None
    dedupe_key: str
    canonical_id: str | None
    tags: list[str]
    raw: dict


@dataclass
class Analysis:
    job_id: str
    rules: dict
    llm: dict | None
    llm_provider: str | None
    llm_model: str | None
    prompt_version: str | None
    analysed_sha: str | None
    stage: str | None
    role_family: str | None
    score: int
    breakdown: dict
    status: str
    analysed_at: str
