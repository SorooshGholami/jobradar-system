"""Optional LLM analysis. Providers are tried in config order. The model does not score."""

from __future__ import annotations

import json
import re
import time
from typing import Callable, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from jobradar.config import LLMConfig
from jobradar.logging_setup import log_event

# After this many 429s in a row from one provider, stop using it for the run.
# Guards against a daily limit whose message is not recognised by is_daily_limit.
MAX_CONSECUTIVE_RATE_LIMITS = 3

# A 5xx such as Gemini's 503 "high demand" is retried once, after this wait.
UNAVAILABLE_RETRY_SECONDS = 20
_UNAVAILABLE_STATUSES = {500, 502, 503, 504}
# A refused key or network (bad key, forbidden, unsupported country when the VPN drops mid-run)
# is refused again on every later call, so the provider stops for the run after the first one.
_REFUSED_STATUSES = {401, 403}
# Gemini answers 400 "User location is not supported for the API use." from such a country.
_LOCATION_MARKERS = ("location is not supported", "unsupported_country")
REQUEST_TIMEOUT_SECONDS = 120

_DAILY_MARKERS = ("per day", "perday", "daily", "(rpd)", "(tpd)")
_FENCE = re.compile(r"^\s*```[a-zA-Z]*\s*\n(.*?)\n?\s*```\s*$", re.DOTALL)

SYSTEM_PROMPT = """You are a precise recruiting analyst. You read one job post from Europe (Poland, Netherlands,
Germany, Estonia, or Sweden) or Iran (IR, domestic Persian/English market where the candidate already lives
and speaks native Persian with no work permit needed) and compare it with one candidate profile. Use only
facts stated in the post. If something is not stated, use null or "unknown". Never guess salaries, years or
languages. Return only JSON matching the schema."""

RETRY_NOTE = "Return only valid JSON matching the schema."


class LanguageNeed(BaseModel):
    model_config = ConfigDict(extra="ignore")
    language: str
    level: str | None = None
    required: bool = False


class SalaryInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")
    min: float | None = None
    max: float | None = None
    currency: str | None = None
    period: str | None = None
    gross_net: str | None = None


class LLMJobAnalysis(BaseModel):
    model_config = ConfigDict(extra="ignore")
    stage: str
    role_family: str
    skill_match_pct: int = Field(ge=0, le=100)
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    years_required: int | None = None
    degree_required: str
    polish: str
    other_languages: list[LanguageNeed] = Field(default_factory=list)
    foreigners_signal: bool
    foreigners_evidence: str = ""
    contract: str
    work_mode: str
    city: str | None = None
    salary: SalaryInfo | None = None
    summary: str
    why_fit: str
    red_flags: list[str] = Field(default_factory=list)
    cv_version: str
    # Asked from prompt v3 on; results stored before have none.
    seniority: str = "unknown"


class RateLimited(Exception):
    def __init__(self, retry_after: float = 0, message: str = "429"):
        super().__init__(message)
        self.retry_after = retry_after


class QuotaExhausted(Exception):
    pass


class ProviderUnavailable(Exception):
    """A transient server-side failure (5xx, timeout, connection error)."""

    def __init__(self, status: int | None = None):
        super().__init__(f"unavailable ({status})" if status else "unavailable")
        self.status = status


class ProviderRefused(Exception):
    """The provider refuses this key or this network (401, 403, unsupported location)."""

    def __init__(self, status: int | None = None):
        super().__init__(f"refused ({status})" if status else "refused")
        self.status = status


class ProviderClient(Protocol):
    name: str
    model: str

    def complete(self, messages: list[dict[str, str]]) -> str: ...


def build_user_prompt(
    profile_yaml: str,
    title: str,
    company: str | None,
    location: str | None,
    tags: list[str],
    description: str,
    country: str | None = None,
) -> str:
    tag_text = ", ".join(tags) if tags else ""
    country_line = f"\nCountry: {country}" if country else ""
    return f"""CANDIDATE PROFILE
{profile_yaml}

ROLE FAMILIES
A: linux_admin, noc, infrastructure, automation, production_support, technical_support
B: network_admin, soc, security, datacenter
C: it_support, iot
D: devops, web (web / full-stack / front-end development)
none: anything else, including customer service, call or contact centre, sales and other software development

JOB POST
Title: {title}
Company: {company or ""}
Location: {location or ""}{country_line}
Source tags: {tag_text}
Description:
{description}

FIELD RULES
- seniority: the level the post asks for, from the title or the text. "senior" when it asks for a senior, expert or principal; "lead" when the person would lead or manage a team; "unknown" when not stated.
- degree_required: "required" only when a degree is demanded with no alternative. "A degree or N years of experience" is "preferred".
- work_mode: "remote" only when the job is remote only. A choice of office or remote work is "hybrid".
- polish: Polish language requirement (for jobs outside Poland, use "not_required" unless Polish is mentioned). List any other required local language (German, Dutch, Swedish, Estonian, etc.) in other_languages with required=true.
- Iran (IR) government / bank exams (source tags containing "آزمون استخدامی", "استخدام دولتی", or "استخدام بانک"): keep stage="B" and role_family="gov_bank_exam" (unless it is specifically a single IT role in stage A/B/C/D), and mention registration dates and whether IT/computer/general positions are included in summary.

Return JSON with exactly these keys:
{{
  "stage": "A|B|C|D|none",
  "seniority": "trainee|junior|mid|senior|lead|unknown",
  "role_family": "string",
  "skill_match_pct": 0-100,
  "matched_skills": ["..."],
  "missing_skills": ["..."],
  "years_required": int|null,
  "degree_required": "required|preferred|no|unknown",
  "polish": "required|nice_to_have|not_required|unknown",
  "other_languages": [{{"language": "...", "level": "...", "required": true|false}}],
  "foreigners_signal": true|false,
  "foreigners_evidence": "quote of at most 20 words, or empty",
  "contract": "uop|b2b|civil|mixed|unknown",
  "work_mode": "onsite|hybrid|remote|unknown",
  "city": "string|null",
  "salary": {{"min": number|null, "max": number|null, "currency": "string|null",
             "period": "month|year|hour|null", "gross_net": "gross|net|null"}},
  "summary": "at most 40 words about the job itself (role, main duties, key requirements), not about the candidate",
  "why_fit": "at most 40 words",
  "red_flags": ["..."],
  "cv_version": "CV-1|CV-2|CV-3"
}}"""


def parse_analysis(payload: str) -> dict:
    # Gemini wraps JSON in a ```json fence even with response_format=json_object.
    fenced = _FENCE.match(payload)
    if fenced:
        payload = fenced.group(1)
    data = json.loads(payload)
    model = LLMJobAnalysis.model_validate(data)
    return model.model_dump()


class OpenAICompatibleProvider:
    """One OpenAI-SDK client pointed at a provider base_url."""

    def __init__(
        self,
        name: str,
        model: str,
        api_key: str,
        base_url: str,
        temperature: float,
        *,
        send_temperature: bool = True,
        reasoning_effort: str | None = None,
    ):
        from openai import OpenAI

        self.name = name
        self.model = model
        self.temperature = temperature
        self.send_temperature = send_temperature
        self.reasoning_effort = reasoning_effort
        # max_retries=0: the SDK would otherwise resend 429/5xx on its own, outside
        # the token bucket and the daily call counter.
        self._client = OpenAI(api_key=api_key, base_url=base_url, max_retries=0, timeout=REQUEST_TIMEOUT_SECONDS)
        self.last_usage: dict[str, int | None] | None = None

    def complete(self, messages: list[dict[str, str]]) -> str:
        from openai import APIConnectionError, APIStatusError, RateLimitError

        self.last_usage = None
        options: dict = {}
        if self.send_temperature:
            options["temperature"] = self.temperature
        if self.reasoning_effort:
            options["reasoning_effort"] = self.reasoning_effort
        try:
            response = self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                response_format={"type": "json_object"},
                **options,
            )
        except RateLimitError as exc:
            _raise_limit(exc)
        except APIStatusError as exc:
            status = getattr(exc, "status_code", None)
            if status == 429:
                _raise_limit(exc)
            if status in _UNAVAILABLE_STATUSES:
                raise ProviderUnavailable(status) from exc
            if status in _REFUSED_STATUSES or (status == 400 and any(marker in str(exc).lower() for marker in _LOCATION_MARKERS)):
                raise ProviderRefused(status) from exc
            raise
        except APIConnectionError as exc:  # includes timeouts
            raise ProviderUnavailable() from exc
        self.last_usage = _usage(response)
        content = response.choices[0].message.content or ""
        return content


def _usage(response) -> dict[str, int | None]:
    """Billed tokens of a chat completion; reasoning tokens are part of the output tokens."""
    usage = getattr(response, "usage", None)
    details = getattr(usage, "completion_tokens_details", None)
    return {
        "input_tokens": getattr(usage, "prompt_tokens", None),
        "output_tokens": getattr(usage, "completion_tokens", None),
        "reasoning_tokens": getattr(details, "reasoning_tokens", None),
    }


def _raise_limit(exc: Exception) -> None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", {}) or {}
    retry_after = 0.0
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw:
        try:
            retry_after = float(raw)
        except ValueError:
            retry_after = 0.0
    if is_daily_limit(str(exc)):
        raise QuotaExhausted(str(exc)[:300]) from exc
    raise RateLimited(retry_after, str(exc)[:300]) from exc


def is_daily_limit(message: str) -> bool:
    """True for a per-day limit. The word "quota" alone is not enough: Gemini uses it
    for per-minute limits too."""
    text = message.lower()
    return any(marker in text for marker in _DAILY_MARKERS)


class TokenBucket:
    def __init__(self, per_minute: int, sleeper: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        self.interval = 60.0 / per_minute if per_minute > 0 else 0.0
        self.sleeper = sleeper
        self.clock = clock
        self._next = 0.0

    def wait(self) -> None:
        if self.interval <= 0:
            return
        now = self.clock()
        if now < self._next:
            self.sleeper(self._next - now)
            now = self.clock()
        self._next = now + self.interval


def providers_from_config(config: LLMConfig, env: dict[str, str] | None = None) -> list[OpenAICompatibleProvider]:
    import os

    source = env if env is not None else os.environ
    built = []
    for provider in config.providers:
        key = source.get(provider.api_key_env, "")
        if not key:
            continue
        built.append(
            OpenAICompatibleProvider(
                name=provider.name,
                model=provider.model,
                api_key=key,
                base_url=provider.base_url,
                temperature=config.temperature,
                send_temperature=provider.send_temperature,
                reasoning_effort=provider.reasoning_effort,
            )
        )
    return built


def provider_key_status(config: LLMConfig) -> list[dict[str, str | bool]]:
    """Whether each key is set. Never the value."""
    import os

    status = []
    for provider in config.providers:
        status.append({"name": provider.name, "env": provider.api_key_env, "set": bool(os.environ.get(provider.api_key_env))})
    return status


class LLMAnalyser:
    def __init__(
        self,
        providers: list[ProviderClient],
        *,
        prompt_version: str,
        bucket: TokenBucket | None = None,
        sleeper: Callable[[float], None] = time.sleep,
    ):
        self.providers = providers
        self.prompt_version = prompt_version
        self.bucket = bucket or TokenBucket(10, sleeper=sleeper)
        self.sleeper = sleeper
        self.stopped = False
        self.calls = 0
        self._usage: list[dict] = []
        self.last_error: str | None = None
        self._exhausted: set[str] = set()
        self._rate_limit_streak: dict[str, int] = {}
        self._unavailable_streak: dict[str, int] = {}

    def _note_call(self, provider: ProviderClient, answered: bool) -> None:
        usage = (getattr(provider, "last_usage", None) or {}) if answered else {}
        self._usage.append({"provider": provider.name, "model": provider.model, "answered": answered, **usage})

    def take_usage(self) -> list[dict]:
        """The requests made since the last take, with their tokens (see db.llm_calls)."""
        taken, self._usage = self._usage, []
        return taken

    def _exhaust(self, provider: ProviderClient, reason: str) -> None:
        self._exhausted.add(provider.name)
        log_event("llm_provider_stopped", provider=provider.name, reason=reason)
        if all(item.name in self._exhausted for item in self.providers):
            self.stopped = True

    def analyse(self, user_prompt: str) -> tuple[dict | None, str | None, str | None, str]:
        """Return (payload, provider, model, status). status is llm or llm_failed.

        A provider that hits its daily quota, refuses the key or the network once, or
        returns MAX_CONSECUTIVE_RATE_LIMITS 429s in a row, is skipped for the rest of the
        run and the next provider is used. When every provider is out, further calls in this run are stopped.
        Error reasons hold only provider names and error types, never response text.
        """
        if self.stopped or not self.providers:
            return None, None, None, "llm_failed"
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]
        errors: list[str] = []
        for provider in [item for item in self.providers if item.name not in self._exhausted]:
            for attempt in (1, 2):
                prompt = messages
                if attempt == 2:
                    prompt = messages + [{"role": "user", "content": RETRY_NOTE}]
                try:
                    self.bucket.wait()
                    self.calls += 1
                    answer = None
                    try:
                        answer = provider.complete(prompt)
                    finally:
                        self._note_call(provider, answer is not None)
                    result = parse_analysis(answer)
                except QuotaExhausted:
                    errors.append(f"{provider.name}: daily quota")
                    self._exhaust(provider, "daily_quota")
                    break
                except ProviderRefused as exc:
                    errors.append(f"{provider.name}: {exc}")
                    self._exhaust(provider, "refused")
                    break
                except RateLimited as exc:
                    errors.append(f"{provider.name}: rate limited")
                    streak = self._rate_limit_streak.get(provider.name, 0) + 1
                    self._rate_limit_streak[provider.name] = streak
                    if streak >= MAX_CONSECUTIVE_RATE_LIMITS:
                        self._exhaust(provider, "repeated_rate_limit")
                    elif exc.retry_after > 0:
                        self.sleeper(min(exc.retry_after, 60))
                    break
                except ProviderUnavailable as exc:
                    if attempt == 1:
                        self.sleeper(UNAVAILABLE_RETRY_SECONDS)
                        continue
                    errors.append(f"{provider.name}: {exc}")
                    streak = self._unavailable_streak.get(provider.name, 0) + 1
                    self._unavailable_streak[provider.name] = streak
                    if streak >= MAX_CONSECUTIVE_RATE_LIMITS:
                        self._exhaust(provider, "repeated_unavailable")
                    break
                except (json.JSONDecodeError, ValidationError, ValueError) as exc:
                    errors.append(f"{provider.name}: invalid JSON ({type(exc).__name__})")
                    if attempt == 2:
                        break
                    continue
                except Exception as exc:  # a provider outage should not kill the run
                    errors.append(f"{provider.name}: {type(exc).__name__}")
                    break
                self._rate_limit_streak[provider.name] = 0
                self._unavailable_streak[provider.name] = 0
                return result, provider.name, provider.model, "llm"
        self.last_error = "; ".join(errors) or "no provider available"
        log_event("llm_failed", reason=self.last_error)
        return None, None, None, "llm_failed"
