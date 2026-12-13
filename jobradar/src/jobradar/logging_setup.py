"""JSON-lines logging to stderr. Never secrets or full descriptions."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from typing import Any

_SECRET_KEYS = {"api_key", "authorization", "groq_api_key", "gemini_api_key", "token", "password", "secret"}


def log_event(event: str, **fields: Any) -> None:
    clean = {}
    for key, value in fields.items():
        if key.lower() in _SECRET_KEYS:
            continue
        if key in {"description", "raw", "raw_json", "prompt", "messages"}:
            continue
        if isinstance(value, str) and len(value) > 500 and key not in {"error", "query"}:
            value = value[:500]
        clean[key] = value
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "event": event,
        **clean,
    }
    print(json.dumps(record, default=str, ensure_ascii=False), file=sys.stderr, flush=True)
