"""Load and validate config.yaml and profile.yaml. Unknown keys fail."""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from jobradar.logging_setup import log_event


COUNTRY_NAMES: dict[str, str] = {
    "PL": "Poland",
    "NL": "Netherlands",
    "DE": "Germany",
    "EE": "Estonia",
    "SE": "Sweden",
    "IR": "Iran",
}


def parse_country_query(query: str, default_country: str = "PL") -> tuple[str, str]:
    """Split 'DE:linux administrator' -> ('DE', 'linux administrator'); plain queries use default_country."""
    if len(query) > 3 and query[2] == ":" and query[:2].isalpha() and query[:2].isupper():
        return query[:2], query[3:]
    return default_country.upper(), query


def format_country_query(country: str, query: str, default_country: str = "PL") -> str:
    """Tag non-default country queries as 'CC:query'; keep default country bare for backwards compatibility."""
    code = country.upper()
    if code == default_country.upper():
        return query
    return f"{code}:{query}"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RunConfig(StrictModel):
    timezone: str = "Europe/Warsaw"
    data_dir: str
    lock_file: str
    backups_keep: int = 3
    # Roles are deleted once no copy is open, unless applied to (jobradar.retention): a Hexjobs /
    # pracuj copy when no run listed it for keep_unseen_days or its board expiry passed, a LinkedIn /
    # Indeed copy keep_jobs_days after it was posted or found (0 = keep everything). Deleted roles
    # are remembered (ids only) for forget_days.
    keep_jobs_days: int = 14
    keep_unseen_days: int = 3
    forget_days: int = 30
    hours_old: int = 48
    user_agent: str
    # Runs and online commands stop unless the public IP is in this country ("" = no check).
    required_country: str = "US"
    # The daily task stops a run after 2 hours, before its backup. After this many minutes no new
    # LLM call starts; the jobs left are checked by the next run (0 = no limit).
    llm_stop_after_minutes: int = 100
    # After this many minutes a run collects nothing more and wraps up (0 = no limit). Counted on
    # the wall clock, so a run frozen by sleep ends soon after the computer wakes (2026-10-17: one
    # resumed after 38 hours and had held the run lock all that time).
    max_run_minutes: int = 115


class ScheduleConfig(StrictModel):
    # Local time (this computer's zone): the earliest the daily run may start. The panel starts it
    # once the computer is up (below); 2026-10-19: it is off or asleep from 21:00 to 09:00.
    daily_at: str = "09:00"
    # The daily run, catch-ups and LinkedIn ticks wait this long after the computer starts or
    # wakes (the panel sees both), so they do not run into the morning's start-up.
    startup_delay_minutes: int = 15
    # No daily run or catch-up starts at or after this local time: one takes 40-90 minutes
    # (run.max_run_minutes caps it) and the computer goes to sleep at 21:00.
    daily_latest: str = "19:00"
    # No LinkedIn tick starts at or after this local time (a tick takes about 5 minutes).
    linkedin_until: str = "20:45"
    # No automatic run on these days (daily, catch-up, LinkedIn ticks); Run now still works.
    days_off: list[str] = Field(default_factory=lambda: ["friday"])
    # No LinkedIn tick in this local window ("" = none). Since 1.16.0 the ticks wait for the day's
    # daily run instead; kept for older configs.
    linkedin_quiet: str = ""


class LocationsConfig(StrictModel):
    country: str = "PL"
    countries: list[str] = Field(default_factory=list)
    target_cities: list[str]
    target_cities_by_country: dict[str, list[str]] = Field(default_factory=dict)
    keep_unknown_city: bool = True
    city_aliases: dict[str, str] = Field(default_factory=dict)

    @property
    def active_countries(self) -> list[str]:
        raw = self.countries or [self.country]
        seen: list[str] = []
        for item in raw:
            code = str(item).strip().upper()
            if code and code not in seen:
                seen.append(code)
        return seen or [self.country.upper()]

    def cities_for(self, country: str) -> list[str]:
        code = country.upper()
        for key, cities in self.target_cities_by_country.items():
            if key.upper() == code:
                return list(cities)
        if code == self.country.upper():
            return list(self.target_cities)
        return []


class HexjobsSource(StrictModel):
    enabled: bool = True
    endpoint: str
    delay_seconds: float = 2
    # Results taken per query, in pages of up to 100. The search ranks by relevance, not date, so
    # with 50 the same offers came back every day and new ones stayed below (2026-10-12).
    limit: int = 200
    # Detail pages fetched per run for offers not seen yet; the rest wait for the next run.
    max_details_per_run: int = 250
    # Queries rotated per run across active countries (0 = run every query).
    max_queries_per_run: int = 0


class IndeedSource(StrictModel):
    enabled: bool = True
    delay_seconds: float = 3
    results_per_query: int = 50
    # Queries rotated per run across active countries (0 = run every query).
    max_queries_per_run: int = 0


class LinkedInSource(StrictModel):
    enabled: bool = True
    delay_seconds: float = 15
    results_per_query: int = 25
    max_queries_per_run: int = 8
    # Wait before each job page (JobSpy opens them back to back). 0 = off.
    detail_delay_seconds: float = 10
    # After a 429 the run waits this long and goes on with the next query, at most block_waits
    # times; then LinkedIn stops for the run. 0 waits = stop at once.
    block_wait_seconds: float = 600
    block_waits: int = 2
    # After a rate limit (429) the panel runs LinkedIn alone again this many hours later
    # (0 = off), at most max_retries times after one blocked run. Not used while trickling.
    retry_after_hours: float = 1
    max_retries: int = 2
    # Trickle: the panel runs LinkedIn alone every this many minutes, trickle_queries searches at
    # a time, around the clock; the other runs leave LinkedIn out (0 = LinkedIn in every run).
    # A 429 pauses the ticks pause_after_block_hours; long_pause_after_blocks in a row,
    # long_pause_hours.
    trickle_every_minutes: int = 0
    trickle_queries: int = 1
    pause_after_block_hours: float = 6
    long_pause_after_blocks: int = 3
    long_pause_hours: float = 24


class DevITJobsSource(StrictModel):
    enabled: bool = True
    delay_seconds: float = 2
    boards: dict[str, str] = Field(default_factory=lambda: {"NL": "https://devitjobs.nl", "DE": "https://germantechjobs.de"})


class ArbeitnowSource(StrictModel):
    enabled: bool = True
    delay_seconds: float = 1
    endpoint: str = "https://www.arbeitnow.com/api/job-board-api"
    max_pages: int = 5


class JobTechSource(StrictModel):
    enabled: bool = True
    delay_seconds: float = 0.5
    endpoint: str = "https://jobsearch.api.jobtechdev.se/search"
    results_per_query: int = 50


class CveeSource(StrictModel):
    enabled: bool = True
    delay_seconds: float = 1.5
    endpoint: str = "https://cv.ee/api/v1/vacancy-search-service/search"
    site_url: str = "https://cv.ee"
    limit: int = 100
    max_details_per_run: int = 100


class MeetFrankSource(StrictModel):
    enabled: bool = True
    delay_seconds: float = 1
    endpoint: str = "https://api.meetfrank.com/ai/jobs"
    max_pages_per_country: int = 5
    page_size: int = 50


class RelocateMeSource(StrictModel):
    enabled: bool = True
    delay_seconds: float = 1.5
    base_url: str = "https://relocate.me"
    max_details_per_run: int = 30


class EuresSource(StrictModel):
    enabled: bool = True
    delay_seconds: float = 1
    endpoint: str = "https://europa.eu/eures/api/jv-searchengine/public/jv-search/search"
    results_per_query: int = 30
    max_queries_per_run: int = 30


class IranEstekhdamSource(StrictModel):
    enabled: bool = True
    delay_seconds: float = 1.5
    base_url: str = "https://iranestekhdam.ir"
    categories: list[str] = Field(
        default_factory=lambda: [
            "استخدام-دولتی-سازمانی-سراسری",
            "استخدام-بانک-ها",
            "استخدام-کارشناس-شبکه",
            "استخدام-تکنسین-شبکه",
            "استخدام-مهندس-it",
            "استخدام-مهندس-کامپیوتر",
            "استخدام-مهندس-نرم-افزار",
            "استخدام-برنامه-نویس-پایتون-python",
            "استخدام-برنامه-نویس-وب",
            "استخدام-تکنسین-کامپیوتر",
            "استخدام-رشته-فناوری-اطلاعات-و-ارتباطات",
        ]
    )
    max_pages_per_category: int = 1
    max_details_per_run: int = 80


class EEstekhdamSource(StrictModel):
    enabled: bool = True
    delay_seconds: float = 1.0
    base_url: str = "https://www.e-estekhdam.com"
    include_gov: bool = True
    positions: list[str] = Field(
        default_factory=lambda: [
            "متخصص-شبکه",
            "تکنسین-شبکه",
            "مدیر-سرور",
            "کارشناس-امنیت-سایبری",
            "Help-Desk",
            "مهندس-کامپیوتر",
            "تکنسین-کامپیوتر",
            "برنامه-نویس",
            "پشتیبان-نرم\u200cافزار",
            "پشتیبان-سایت",
            "متخصص-پایگاه-داده",
            "نصاب-شبکه",
        ]
    )
    max_pages: int = 6
    max_details_per_run: int = 120


class SourcesConfig(StrictModel):
    hexjobs: HexjobsSource
    devitjobs: DevITJobsSource = Field(default_factory=DevITJobsSource)
    arbeitnow: ArbeitnowSource = Field(default_factory=ArbeitnowSource)
    jobtech: JobTechSource = Field(default_factory=JobTechSource)
    cvee: CveeSource = Field(default_factory=CveeSource)
    meetfrank: MeetFrankSource = Field(default_factory=MeetFrankSource)
    relocateme: RelocateMeSource = Field(default_factory=RelocateMeSource)
    eures: EuresSource = Field(default_factory=EuresSource)
    iranestekhdam: IranEstekhdamSource = Field(default_factory=IranEstekhdamSource)
    eestekhdam: EEstekhdamSource = Field(default_factory=EEstekhdamSource)
    indeed: IndeedSource
    linkedin: LinkedInSource


class QueryStage(StrictModel):
    enabled: bool = True
    en: list[str] = Field(default_factory=list)
    pl: list[str] = Field(default_factory=list)


class QueriesConfig(StrictModel):
    stage_a: QueryStage
    stage_b: QueryStage
    stage_c: QueryStage
    stage_d: QueryStage


class LLMProvider(StrictModel):
    name: str
    base_url: str
    api_key_env: str
    model: str
    # False for models that only take their default temperature (gpt-6-luna answers 400 to 0).
    send_temperature: bool = True
    # Sent as reasoning_effort when set (low / medium / high); None leaves the model's default.
    reasoning_effort: str | None = None


class LLMConfig(StrictModel):
    enabled: bool = True
    max_calls_per_day: int = 100
    requests_per_minute: int = 10
    temperature: float = 0
    max_description_chars: int = 8000
    prompt_version: str = "v1"
    providers: list[LLMProvider] = Field(default_factory=list)


class ScoringConfig(StrictModel):
    stage_d_unlocked: bool = False
    stage_bonus: dict[str, int]
    years_penalty: dict[str, int]
    polish: dict[str, int]
    contract: dict[str, int]
    remote_only: int = -30
    degree_required: int = -10
    foreigners_signal: int = 15
    english_posting: int = 10
    llm_skip_below_rules_score: int = 35
    # Highest score allowed when the title is excluded (senior, lead, ...) or off-domain.
    excluded_cap: int = 30
    # Penalty when a language other than Polish and the ones below is required.
    other_language_required: int = -40
    spoken_languages: list[str] = Field(default_factory=lambda: ["English", "Persian"])
    # A job the LLM should analyse but has not yet (daily budget or provider down).
    pending_llm: int = -10
    # A post shorter than thin_description_chars says too little to trust its neutral "unknown"s.
    thin_description: int = -15
    thin_description_chars: int = 1000
    # Added to every post of a company that states relocation / visa / work permit in any of
    # its posts (recruitment agencies excluded), or that is listed in sponsor_companies.
    company_hires_foreigners: int = 10
    sponsor_companies: list[str] = Field(default_factory=list)
    # Shift work found in the text or in the LLM red flags; night shift replaces shift. 0 = off.
    shift_work: int = -5
    night_shift: int = -10
    # The post refuses visa sponsorship or wants an existing work permit / EU citizenship.
    no_sponsorship: int = -40


class ScoreColors(StrictModel):
    high: int = 80
    mid: int = 60


class PanelConfig(StrictModel):
    host: str = "127.0.0.1"
    port: int = 8765
    catch_up_after_hours: int = 26
    progress_poll_seconds: float = 2
    default_min_score: int = 50
    # The inbox hides new jobs not seen by any source for this many days (0 = off) and expired ones.
    hide_unseen_after_days: int = 10
    # Inbox rows of roles found (or posted) within this many days get a "New" flag.
    new_days: int = 3
    score_colors: ScoreColors = Field(default_factory=ScoreColors)
    reduce_effects: bool = False
    # The read-only observer (~/jobradar-system/jobradar-observer): the top bar links to it, and
    # its "Panel" buttons come back here as /?job=<id>. "" hides the link.
    observer_url: str = "http://127.0.0.1:8770"


class NotifyConfig(StrictModel):
    # Windows toast after a run that found new jobs at or above min_score.
    enabled: bool = True
    min_score: int = 80
    triggers: list[str] = Field(default_factory=lambda: ["scheduler", "catch_up", "retry", "trickle"])
    max_listed: int = 3


class AppConfig(StrictModel):
    run: RunConfig
    locations: LocationsConfig
    sources: SourcesConfig
    queries: QueriesConfig
    llm: LLMConfig
    scoring: ScoringConfig
    panel: PanelConfig
    notify: NotifyConfig = Field(default_factory=NotifyConfig)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)

    @property
    def data_dir(self) -> Path:
        return expand_path(self.run.data_dir)

    @property
    def lock_path(self) -> Path:
        return expand_path(self.run.lock_file)


class SkillCluster(StrictModel):
    name: str
    weight: int
    keywords: list[str]


class Candidate(StrictModel):
    headline: str
    location_now: str
    relocation: str
    languages: dict[str, str]
    education: str
    experience: list[str]
    max_years_target: int


class Profile(StrictModel):
    candidate: Candidate
    skill_clusters: list[SkillCluster]
    known_gaps: list[str]
    cv_versions: dict[str, list[str]]
    projects: list[str]
    quick_copy: dict[str, str] = Field(default_factory=dict)


def quick_copy_items(profile: Profile) -> list[tuple[str, str]]:
    """Label/value snippets for one-click clipboard copy in the panel drawer.

    Uses profile.quick_copy when configured; otherwise derives defaults from candidate fields.
    """
    custom = [
        (str(label).strip(), str(value).strip())
        for label, value in profile.quick_copy.items()
        if str(label).strip() and str(value).strip()
    ]
    if custom:
        return custom
    cand = profile.candidate
    defaults = [
        ("Headline", cand.headline),
        ("Work permit", cand.relocation),
        ("Location", cand.location_now),
        ("Education", cand.education),
        ("Experience", cand.experience[0] if cand.experience else ""),
    ]
    return [(label, value.strip()) for label, value in defaults if value and value.strip()]


def expand_path(value: str) -> Path:
    return Path(os.path.expanduser(value)).resolve()


def config_dir() -> Path:
    return Path.home() / ".config" / "jobradar"


def config_path() -> Path:
    return config_dir() / "config.yaml"


def profile_path() -> Path:
    return config_dir() / "profile.yaml"


def env_path() -> Path:
    return config_dir() / ".env"


def load_dotenv(path: Path | None = None) -> None:
    """Load KEY=VALUE lines. Never prints values. Does not override existing env."""
    path = path or env_path()
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"Missing config file: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must be a YAML mapping")
    return data


def load_config(path: Path | None = None) -> AppConfig:
    path = path or config_path()
    try:
        return AppConfig.model_validate(_read_yaml(path))
    except Exception as exc:
        log_event("config_invalid", path=str(path), error=type(exc).__name__)
        raise


def load_profile(path: Path | None = None) -> Profile:
    path = path or profile_path()
    return Profile.model_validate(_read_yaml(path))


def enabled_queries(config: AppConfig) -> list[tuple[str, str, str]]:
    """Return (stage, language, query) for every enabled stage, English then Polish."""
    out: list[tuple[str, str, str]] = []
    for stage_name in ("stage_a", "stage_b", "stage_c", "stage_d"):
        stage: QueryStage = getattr(config.queries, stage_name)
        if not stage.enabled:
            continue
        label = stage_name[-1].upper()
        for query in stage.en:
            out.append((label, "en", query))
        for query in stage.pl:
            out.append((label, "pl", query))
    return out


def least_recent_queries(queries: list[str], cap: int, last_done: dict[str, str]) -> list[str]:
    """The cap queries collected longest ago (never collected first, ties in config order).

    last_done maps a query to the start of its newest fully collected run, so a query that
    was blocked or skipped keeps its turn instead of waiting for the next round."""
    if cap <= 0 or len(queries) <= cap:
        return list(queries)
    order = sorted(range(len(queries)), key=lambda index: (last_done.get(queries[index], ""), index))
    return [queries[index] for index in order[:cap]]
