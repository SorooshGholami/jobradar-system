"""Shared source types, throttle and blocked-response handling."""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from typing import Callable

from jobradar.models import RawJob

BACKOFF_SECONDS = (5, 15, 45)


class SourceBlocked(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.status = "blocked"


class SourceFailure(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.status = "error"


@dataclass
class QueryOutcome:
    query: str
    jobs: list[RawJob] = field(default_factory=list)
    status: str = "ok"
    error: str | None = None
    duration_ms: int = 0

    @property
    def fetched(self) -> int:
        return len(self.jobs)


def describe_error(exc: BaseException) -> str:
    """'Type: message' of an error, or of every error inside an exception group (the MCP client
    raises "unhandled errors in a TaskGroup (1 sub-exception)", which says nothing by itself)."""
    leaves: list[str] = []

    def walk(error: BaseException) -> None:
        if isinstance(error, BaseExceptionGroup):
            for inner in error.exceptions:
                walk(inner)
        else:
            text = str(error).strip()
            leaves.append(f"{type(error).__name__}: {text}" if text else type(error).__name__)

    walk(exc)
    return "; ".join(dict.fromkeys(leaves)) or type(exc).__name__


def throttle(delay_seconds: float, sleeper: Callable[[float], None] = time.sleep, rng: random.Random | None = None) -> None:
    """Minimum delay plus jitter of 0–50%."""
    if delay_seconds <= 0:
        return
    roll = (rng or random).random()
    sleeper(delay_seconds * (1 + 0.5 * roll))


def is_blocked_status(status_code: int | None) -> bool:
    return status_code in (403, 429)


def looks_like_challenge(body: str | None) -> bool:
    text = (body or "")[:8000].lower()
    return "just a moment" in text or "cf-challenge" in text or "challenges.cloudflare.com" in text


def run_with_backoff(operation: Callable[[], object], sleeper: Callable[[float], None] = time.sleep):
    """On 403/429, wait 5s, 15s, 45s and retry. Then raise SourceBlocked."""
    attempt = 0
    while True:
        try:
            return operation()
        except SourceBlocked:
            if attempt >= len(BACKOFF_SECONDS):
                raise
            sleeper(BACKOFF_SECONDS[attempt])
            attempt += 1
