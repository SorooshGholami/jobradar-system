import json

from jobradar.pipeline import llm as llm_module
from jobradar.pipeline.llm import (
    MAX_CONSECUTIVE_RATE_LIMITS,
    UNAVAILABLE_RETRY_SECONDS,
    LLMAnalyser,
    OpenAICompatibleProvider,
    ProviderRefused,
    ProviderUnavailable,
    QuotaExhausted,
    RateLimited,
    TokenBucket,
    is_daily_limit,
)

VALID = {
    "stage": "A",
    "role_family": "linux_admin",
    "skill_match_pct": 80,
    "matched_skills": ["linux"],
    "missing_skills": ["docker"],
    "years_required": 2,
    "degree_required": "unknown",
    "polish": "not_required",
    "other_languages": [],
    "foreigners_signal": True,
    "foreigners_evidence": "work permit",
    "contract": "uop",
    "work_mode": "hybrid",
    "city": "Kraków",
    "salary": {"min": None, "max": None, "currency": None, "period": None, "gross_net": None},
    "summary": "Linux role in Kraków.",
    "why_fit": "Matches linux and monitoring.",
    "red_flags": [],
    "cv_version": "CV-1",
}


class FakeProvider:
    def __init__(self, name, responses):
        self.name = name
        self.model = f"{name}-model"
        self.responses = list(responses)
        self.calls = 0

    def complete(self, messages):
        self.calls += 1
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _analyser(providers):
    return LLMAnalyser(providers, prompt_version="v1", bucket=TokenBucket(1000, sleeper=lambda _s: None), sleeper=lambda _s: None)


def test_valid_json():
    provider = FakeProvider("groq", [json.dumps(VALID)])
    payload, name, model, status = _analyser([provider]).analyse("prompt")
    assert status == "llm"
    assert name == "groq"
    assert payload["skill_match_pct"] == 80
    assert provider.calls == 1


def test_invalid_then_valid():
    provider = FakeProvider("groq", ["not json", json.dumps(VALID)])
    payload, _name, _model, status = _analyser([provider]).analyse("prompt")
    assert status == "llm"
    assert provider.calls == 2
    assert payload["stage"] == "A"


def test_invalid_twice_is_llm_failed():
    provider = FakeProvider("groq", ["nope", "still nope"])
    payload, _name, _model, status = _analyser([provider]).analyse("prompt")
    assert status == "llm_failed"
    assert payload is None
    assert provider.calls == 2


def test_429_falls_back_to_second_provider():
    first = FakeProvider("groq", [RateLimited(0, "429")])
    second = FakeProvider("gemini", [json.dumps(VALID)])
    payload, name, _model, status = _analyser([first, second]).analyse("prompt")
    assert status == "llm"
    assert name == "gemini"
    assert payload["cv_version"] == "CV-1"
    assert first.calls == 1
    assert second.calls == 1


def test_daily_quota_stops_later_calls():
    provider = FakeProvider("groq", [QuotaExhausted("daily quota"), json.dumps(VALID)])
    analyser = _analyser([provider])
    _payload, _name, _model, status = analyser.analyse("prompt")
    assert status == "llm_failed"
    assert analyser.stopped is True
    again, _name, _model, again_status = analyser.analyse("prompt")
    assert again is None
    assert again_status == "llm_failed"
    assert provider.calls == 1


def test_daily_quota_on_first_provider_falls_back_to_second():
    first = FakeProvider("groq", [QuotaExhausted("daily quota")])
    second = FakeProvider("gemini", [json.dumps(VALID), json.dumps(VALID)])
    analyser = _analyser([first, second])
    payload, name, _model, status = analyser.analyse("prompt")
    assert (status, name) == ("llm", "gemini")
    assert payload["stage"] == "A"
    assert analyser.stopped is False
    # The exhausted provider is not called again in this run.
    _payload, name, _model, status = analyser.analyse("prompt")
    assert (status, name) == ("llm", "gemini")
    assert first.calls == 1
    assert second.calls == 2


def test_all_providers_exhausted_stops_the_run():
    first = FakeProvider("groq", [QuotaExhausted("daily")])
    second = FakeProvider("gemini", [QuotaExhausted("daily")])
    analyser = _analyser([first, second])
    _payload, _name, _model, status = analyser.analyse("prompt")
    assert status == "llm_failed"
    assert analyser.stopped is True
    assert analyser.analyse("prompt")[3] == "llm_failed"
    assert (first.calls, second.calls) == (1, 1)


def test_repeated_rate_limits_stop_that_provider():
    limits = [RateLimited(0, "429")] * MAX_CONSECUTIVE_RATE_LIMITS
    first = FakeProvider("groq", limits)
    second = FakeProvider("gemini", [json.dumps(VALID)] * (MAX_CONSECUTIVE_RATE_LIMITS + 1))
    analyser = _analyser([first, second])
    for _ in range(MAX_CONSECUTIVE_RATE_LIMITS + 1):
        assert analyser.analyse("prompt")[3] == "llm"
    assert first.calls == MAX_CONSECUTIVE_RATE_LIMITS
    assert second.calls == MAX_CONSECUTIVE_RATE_LIMITS + 1


def test_a_success_resets_the_rate_limit_streak():
    responses = []
    for _ in range(3):
        responses += [RateLimited(0, "429")] * (MAX_CONSECUTIVE_RATE_LIMITS - 1) + [json.dumps(VALID)]
    provider = FakeProvider("groq", responses)
    analyser = _analyser([provider])
    statuses = [analyser.analyse("prompt")[3] for _ in range(len(responses))]
    assert statuses.count("llm") == 3
    assert analyser.stopped is False


def test_daily_limit_detection():
    daily = [
        "Rate limit reached for model `openai/gpt-oss-120b` on requests per day (RPD): Limit 1000, Used 1000",
        "Rate limit reached on tokens per day (TPD): Limit 200000, Used 199000",
        "You exceeded your current quota. quota_id: GenerateRequestsPerDayPerProjectPerModel-FreeTier",
        "Daily limit exceeded",
    ]
    minute = [
        "Rate limit reached on tokens per minute (TPM): Limit 8000, Used 7000. Please try again in 15s.",
        "You exceeded your current quota. quota_id: GenerateRequestsPerMinutePerProjectPerModel-FreeTier",
        "You exceeded your current quota, please check your plan and billing details.",
        "429 Too Many Requests",
    ]
    assert all(is_daily_limit(text) for text in daily)
    assert not any(is_daily_limit(text) for text in minute)


def test_failure_reason_is_kept_and_logged(monkeypatch):
    events = []
    monkeypatch.setattr(llm_module, "log_event", lambda event, **fields: events.append((event, fields)))
    first = FakeProvider("groq", [RateLimited(0, "429 org_secretish")])
    second = FakeProvider("gemini", ["nope", "still nope"])
    analyser = _analyser([first, second])
    assert analyser.analyse("prompt")[3] == "llm_failed"
    assert "groq: rate limited" in analyser.last_error
    assert "gemini: invalid JSON" in analyser.last_error
    assert "org_secretish" not in analyser.last_error
    failed = [fields for event, fields in events if event == "llm_failed"]
    assert failed and failed[0]["reason"] == analyser.last_error


def test_fenced_json_is_accepted_without_a_retry():
    fenced = "```json\n" + json.dumps(VALID, indent=2) + "\n```"
    provider = FakeProvider("gemini", [fenced])
    payload, _name, _model, status = _analyser([provider]).analyse("prompt")
    assert status == "llm"
    assert payload["role_family"] == "linux_admin"
    assert provider.calls == 1


def test_unavailable_is_retried_once_after_a_wait():
    waits = []
    provider = FakeProvider("gemini", [ProviderUnavailable(503), json.dumps(VALID)])
    analyser = LLMAnalyser([provider], prompt_version="v1", bucket=TokenBucket(1000, sleeper=lambda _s: None), sleeper=waits.append)
    assert analyser.analyse("prompt")[3] == "llm"
    assert provider.calls == 2
    assert waits == [UNAVAILABLE_RETRY_SECONDS]


def test_repeated_unavailable_stops_that_provider():
    provider = FakeProvider("gemini", [ProviderUnavailable(503)] * (2 * MAX_CONSECUTIVE_RATE_LIMITS))
    analyser = _analyser([provider])
    for _ in range(MAX_CONSECUTIVE_RATE_LIMITS):
        assert analyser.analyse("prompt")[3] == "llm_failed"
    assert analyser.stopped is True
    assert "gemini: unavailable (503)" in analyser.last_error
    assert analyser.analyse("prompt")[3] == "llm_failed"
    assert provider.calls == 2 * MAX_CONSECUTIVE_RATE_LIMITS


def test_a_refused_provider_stops_at_once_and_the_next_one_is_used():
    """A 403 from an unsupported country (VPN down mid-run) is answered to every call, so the key
    is not sent again from that network."""
    refused = FakeProvider("openai", [ProviderRefused(403)])
    fallback = FakeProvider("gemini", [json.dumps(VALID), json.dumps(VALID)])
    analyser = _analyser([refused, fallback])
    assert analyser.analyse("prompt")[1:] == ("gemini", "gemini-model", "llm")
    assert analyser.analyse("prompt")[3] == "llm"
    assert refused.calls == 1 and analyser.stopped is False


def _status_error(cls, code, message="error"):
    import httpx

    response = httpx.Response(code, request=httpx.Request("POST", "https://example.test/v1/chat/completions"))
    return cls(message, response=response, body=None)


def test_provider_maps_refusals(monkeypatch):
    import openai
    import pytest

    provider = OpenAICompatibleProvider("gemini", "m", "test-key", "https://example.test/v1", 0)
    for error in (
        _status_error(openai.AuthenticationError, 401),
        _status_error(openai.PermissionDeniedError, 403, "unsupported_country_region_territory"),
        _status_error(openai.BadRequestError, 400, "User location is not supported for the API use."),
    ):
        def raise_it(_error=error, **_kwargs):
            raise _error

        monkeypatch.setattr(provider._client.chat.completions, "create", raise_it)
        with pytest.raises(ProviderRefused) as caught:
            provider.complete([{"role": "user", "content": "x"}])
        assert caught.value.status == error.status_code


def test_provider_maps_server_errors_and_never_retries_silently(monkeypatch):
    import openai
    import pytest

    provider = OpenAICompatibleProvider("gemini", "m", "test-key", "https://example.test/v1", 0)
    assert provider._client.max_retries == 0  # every request goes through the bucket and the counter

    def raise_503(**_kwargs):
        raise _status_error(openai.InternalServerError, 503)

    monkeypatch.setattr(provider._client.chat.completions, "create", raise_503)
    with pytest.raises(ProviderUnavailable) as caught:
        provider.complete([{"role": "user", "content": "x"}])
    assert caught.value.status == 503

    def raise_400(**_kwargs):
        raise _status_error(openai.BadRequestError, 400)

    monkeypatch.setattr(provider._client.chat.completions, "create", raise_400)
    with pytest.raises(openai.BadRequestError):
        provider.complete([{"role": "user", "content": "x"}])


class _FakeCompletions:
    def __init__(self):
        self.sent = []

    def create(self, **kwargs):
        self.sent.append(kwargs)
        message = type("Message", (), {"content": json.dumps(VALID)})()
        return type("Response", (), {"choices": [type("Choice", (), {"message": message})()]})()


def _with_fake_client(provider):
    completions = _FakeCompletions()
    provider._client = type("Client", (), {"chat": type("Chat", (), {"completions": completions})()})()
    return provider, completions


def test_provider_sends_temperature_and_reasoning_effort_as_configured():
    """gpt-6-luna answers 400 to temperature 0 ("Only the default (1) value is supported")."""
    default, default_sent = _with_fake_client(OpenAICompatibleProvider("g", "gemini-x", "k", "https://example.test/v1/", 0))
    luna, luna_sent = _with_fake_client(
        OpenAICompatibleProvider("o", "gpt-6-luna", "k", "https://example.test/v1/", 0, send_temperature=False, reasoning_effort="medium")
    )
    default.complete([{"role": "user", "content": "x"}])
    luna.complete([{"role": "user", "content": "x"}])
    assert default_sent.sent[0]["temperature"] == 0 and "reasoning_effort" not in default_sent.sent[0]
    assert "temperature" not in luna_sent.sent[0] and luna_sent.sent[0]["reasoning_effort"] == "medium"


def test_provider_options_come_from_the_config():
    from jobradar.config import LLMConfig, LLMProvider
    from jobradar.pipeline.llm import providers_from_config

    config = LLMConfig(
        temperature=0,
        providers=[LLMProvider(name="openai-luna", base_url="https://example.test/v1/", api_key_env="OPENAI_API_KEY",
                               model="gpt-6-luna", send_temperature=False, reasoning_effort="medium")],
    )
    built = providers_from_config(config, env={"OPENAI_API_KEY": "k"})
    assert (built[0].send_temperature, built[0].reasoning_effort) == (False, "medium")


def test_prompt_asks_for_seniority_and_explains_the_or_cases():
    """gpt-6-luna read "Bachelor's degree OR 3+ years" as degree required (Visa) and "offices or
    remotely" as remote-only (ZEN.COM) on 2026-10-11, also with high reasoning."""
    from jobradar.pipeline.llm import build_user_prompt, parse_analysis

    prompt = build_user_prompt("profile", "Engineer", "Acme", "Kraków", [], "text")
    assert '"seniority": "trainee|junior|mid|senior|lead|unknown"' in prompt
    assert "degree or N years of experience" in prompt and "office or remote" in prompt
    assert parse_analysis(json.dumps(VALID))["seniority"] == "unknown"  # results stored before v3
    assert parse_analysis(json.dumps(VALID | {"seniority": "senior"}))["seniority"] == "senior"


def test_every_request_is_kept_with_its_billed_tokens():
    """The observer shows exact costs from these rows (db.llm_calls)."""

    class MeteredProvider(FakeProvider):
        def complete(self, messages):
            self.last_usage = None
            answer = super().complete(messages)
            self.last_usage = {"input_tokens": 1200, "output_tokens": 700, "reasoning_tokens": 600}
            return answer

    failing = MeteredProvider("luna", [RuntimeError("boom")])
    working = MeteredProvider("lite", ["not json", json.dumps(VALID)])
    analyser = _analyser([failing, working])
    _payload, name, _model, status = analyser.analyse("prompt")
    assert (status, name) == ("llm", "lite")
    usage = analyser.take_usage()
    assert [(row["provider"], row["answered"]) for row in usage] == [("luna", False), ("lite", True), ("lite", True)]
    assert usage[0].get("input_tokens") is None
    assert usage[2] == {"provider": "lite", "model": "lite-model", "answered": True,
                        "input_tokens": 1200, "output_tokens": 700, "reasoning_tokens": 600}
    assert analyser.take_usage() == []


def test_tokens_are_read_from_the_chat_completion():
    from types import SimpleNamespace

    from jobradar.pipeline.llm import _usage

    response = SimpleNamespace(usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5,
                                                     completion_tokens_details=SimpleNamespace(reasoning_tokens=3)))
    assert _usage(response) == {"input_tokens": 10, "output_tokens": 5, "reasoning_tokens": 3}
    assert _usage(SimpleNamespace()) == {"input_tokens": None, "output_tokens": None, "reasoning_tokens": None}
