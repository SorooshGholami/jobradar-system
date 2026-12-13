"""Pick one canonical row per dedupe key. Local/structured boards take priority over aggregators."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

SOURCE_PRIORITY = {
    "hexjobs": 1,
    "relocateme": 1,
    "devitjobs": 2,
    "jobtech": 2,
    "cvee": 2,
    "arbeitnow": 3,
    "meetfrank": 3,
    "eures": 4,
    "linkedin": 4,
    "indeed": 5,
}


def _is_expired(raw_json: str | None, today: str) -> bool:
    try:
        expires = str((json.loads(raw_json or "{}") or {}).get("expires_at") or "")[:10]
    except (ValueError, AttributeError):
        return False
    return bool(expires and expires < today)


def assign_canonical(conn: sqlite3.Connection, keys: set[str] | None = None, *, today: str | None = None) -> int:
    """Set canonical_id. Returns the number of duplicate rows pointed at a canonical job.

    Prefers non-expired copies with descriptions, then higher-priority boards, then the most
    recently seen copy so a re-posted role never keeps an old expired URL as canonical."""
    if keys is None:
        key_rows = conn.execute("SELECT DISTINCT dedupe_key FROM jobs").fetchall()
        keys = {row["dedupe_key"] for row in key_rows}
    day = today or datetime.now(timezone.utc).date().isoformat()
    duplicates = 0
    for key in keys:
        rows = conn.execute(
            "SELECT id, source, first_seen_at, last_seen_at, description, raw_json FROM jobs WHERE dedupe_key = ?",
            (key,),
        ).fetchall()
        if not rows:
            continue
        newest_first = sorted(
            rows,
            key=lambda row: (row["last_seen_at"] or row["first_seen_at"] or "", row["id"]),
            reverse=True,
        )
        ordered = sorted(
            newest_first,
            key=lambda row: (
                1 if _is_expired(row["raw_json"], day) else 0,
                0 if (row["description"] or "").strip() else 1,
                SOURCE_PRIORITY.get(row["source"], 9),
            ),
        )
        winner = ordered[0]["id"]
        conn.execute("UPDATE jobs SET canonical_id = NULL WHERE id = ?", (winner,))
        for row in ordered[1:]:
            conn.execute("UPDATE jobs SET canonical_id = ? WHERE id = ?", (winner, row["id"]))
            duplicates += 1
    return duplicates
