"""SQLite schema, connections and upserts for both databases."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jobradar.models import RawJob

SCHEMA_VERSION = 1

JOBS_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);

CREATE TABLE IF NOT EXISTS jobs (
    id              TEXT PRIMARY KEY,
    source          TEXT NOT NULL,
    source_id       TEXT NOT NULL,
    url             TEXT NOT NULL,
    title           TEXT NOT NULL,
    company         TEXT,
    city            TEXT,
    country         TEXT,
    location_raw    TEXT,
    work_mode_raw   TEXT,
    contract_raw    TEXT,
    salary_min      REAL,
    salary_max      REAL,
    salary_currency TEXT,
    salary_period   TEXT,
    posted_at       TEXT,
    first_seen_at   TEXT NOT NULL,
    last_seen_at    TEXT NOT NULL,
    description     TEXT,
    description_sha TEXT,
    posting_lang    TEXT,
    dedupe_key      TEXT NOT NULL,
    canonical_id    TEXT,
    tags_json       TEXT,
    raw_json        TEXT,
    UNIQUE (source, source_id)
);
CREATE INDEX IF NOT EXISTS idx_jobs_dedupe ON jobs (dedupe_key);
CREATE INDEX IF NOT EXISTS idx_jobs_seen   ON jobs (last_seen_at);

CREATE TABLE IF NOT EXISTS analysis (
    job_id          TEXT PRIMARY KEY REFERENCES jobs (id),
    rules_json      TEXT NOT NULL,
    llm_json        TEXT,
    llm_provider    TEXT,
    llm_model       TEXT,
    prompt_version  TEXT,
    analysed_sha    TEXT,
    stage           TEXT,
    role_family     TEXT,
    score           INTEGER NOT NULL,
    breakdown_json  TEXT NOT NULL,
    status          TEXT NOT NULL,
    analysed_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    run_id      TEXT PRIMARY KEY,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    trigger     TEXT NOT NULL,
    status      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_runs (
    run_id      TEXT NOT NULL REFERENCES runs (run_id),
    source      TEXT NOT NULL,
    query       TEXT NOT NULL,
    fetched     INTEGER NOT NULL DEFAULT 0,
    new         INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL,
    duration_ms INTEGER,
    error       TEXT
);

CREATE TABLE IF NOT EXISTS llm_usage (
    day   TEXT PRIMARY KEY,
    calls INTEGER NOT NULL DEFAULT 0
);

-- One row per LLM request with the tokens the provider billed (for exact costs; read by
-- the observer). answered 0: the request failed and its tokens are unknown.
CREATE TABLE IF NOT EXISTS llm_calls (
    ts               TEXT NOT NULL,
    day              TEXT NOT NULL,
    job_id           TEXT,
    provider         TEXT NOT NULL,
    model            TEXT NOT NULL,
    answered         INTEGER NOT NULL,
    input_tokens     INTEGER,
    output_tokens    INTEGER,
    reasoning_tokens INTEGER
);
CREATE INDEX IF NOT EXISTS idx_llm_calls_day ON llm_calls (day);

-- Roles deleted by retention (ids and dedupe key only), so they are not stored again as new.
CREATE TABLE IF NOT EXISTS forgotten (
    source       TEXT NOT NULL,
    source_id    TEXT NOT NULL,
    dedupe_key   TEXT NOT NULL,
    forgotten_at TEXT NOT NULL,
    PRIMARY KEY (source, source_id)
);
CREATE INDEX IF NOT EXISTS idx_forgotten_key ON forgotten (dedupe_key);

-- LinkedIn job pages opened (1.15.0): the last result (ok, empty, refused, login_wall, gone,
-- error) and the tries, so a page that came back without its text gets one more try later.
CREATE TABLE IF NOT EXISTS linkedin_pages (
    source_id TEXT PRIMARY KEY,
    result    TEXT NOT NULL,
    tries     INTEGER NOT NULL,
    last_try  TEXT NOT NULL
);

-- One row per run that asked LinkedIn (1.15.0): the requests it sent, what the job pages gave,
-- the pages not opened and why, and a keyed fingerprint of the public IP (never the IP), so a
-- block can be matched to an IP change.
CREATE TABLE IF NOT EXISTS linkedin_runs (
    run_id         TEXT PRIMARY KEY,
    at             TEXT NOT NULL,
    ip_fingerprint TEXT,
    ip_changed     INTEGER,
    blocked        INTEGER NOT NULL,
    searches       INTEGER NOT NULL,
    pages          INTEGER NOT NULL,
    ok             INTEGER NOT NULL,
    empty          INTEGER NOT NULL,
    refused        INTEGER NOT NULL,
    login_wall     INTEGER NOT NULL,
    other          INTEGER NOT NULL,
    skipped_known  INTEGER NOT NULL,
    skipped_title  INTEGER NOT NULL,
    skipped_family INTEGER NOT NULL,
    retried        INTEGER NOT NULL,
    recovered      INTEGER NOT NULL
);
"""

TRACKER_SCHEMA = """
CREATE TABLE IF NOT EXISTS applications (
    job_id           TEXT PRIMARY KEY,
    status           TEXT NOT NULL,
    cv_version       TEXT,
    applied_at       TEXT,
    next_action      TEXT,
    next_action_date TEXT,
    notes            TEXT,
    updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id     TEXT NOT NULL,
    at         TEXT NOT NULL,
    from_state TEXT,
    to_state   TEXT NOT NULL,
    note       TEXT
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def job_id(source: str, source_id: str) -> str:
    return hashlib.sha1(f"{source}:{source_id}".encode("utf-8")).hexdigest()


def connect(path: Path, *, wal: bool = False, check_same_thread: bool = True) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if wal:
        conn.execute("PRAGMA journal_mode = WAL")
    return conn


def connect_ro(path: Path, *, check_same_thread: bool = True) -> sqlite3.Connection:
    uri = f"file:{path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    return conn


def migrate_jobs(path: Path) -> None:
    conn = connect(path, wal=True)
    try:
        conn.executescript(JOBS_SCHEMA)
        row = conn.execute("SELECT version FROM schema_version").fetchone()
        if row is None:
            conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
        conn.commit()
    finally:
        conn.close()


def migrate_tracker(path: Path) -> None:
    conn = connect(path)
    try:
        conn.executescript(TRACKER_SCHEMA)
        conn.commit()
    finally:
        conn.close()


def migrate(data_dir: Path) -> tuple[Path, Path]:
    data_dir.mkdir(parents=True, exist_ok=True)
    jobs = data_dir / "jobradar.db"
    tracker = data_dir / "tracker.db"
    migrate_jobs(jobs)
    migrate_tracker(tracker)
    return jobs, tracker


def upsert_job(
    conn: sqlite3.Connection,
    raw: RawJob,
    *,
    city: str | None,
    posting_lang: str,
    description_sha: str,
    dedupe_key: str,
    seen_at: str | None = None,
) -> bool:
    """Insert or refresh a job. Returns True when the row is new.

    last_seen_at always updates. Description fields update only when the
    description hash changes. Listing metadata is refreshed so a later
    sighting can correct title, city, salary and the dedupe key.
    """
    seen_at = seen_at or utc_now()
    jid = job_id(raw.source, raw.source_id)
    existing = conn.execute(
        "SELECT id, work_mode_raw, contract_raw, salary_min, salary_max, salary_currency, salary_period, tags_json, raw_json "
        "FROM jobs WHERE source = ? AND source_id = ?",
        (raw.source, raw.source_id),
    ).fetchone()
    has_text = 1 if (raw.description or "").strip() else 0
    work_mode_raw, contract_raw = raw.work_mode_raw, raw.contract_raw
    salary = (raw.salary_min, raw.salary_max, raw.salary_currency, raw.salary_period)
    tag_list, raw_fields = list(raw.tags), dict(raw.raw)
    if existing is not None and not has_text:
        # A sighting without text (a search card: a Hexjobs summary, a LinkedIn job whose page is
        # not opened again since 1.7.0) lacks what only the full post gives: keep the stored values.
        work_mode_raw = work_mode_raw or existing["work_mode_raw"]
        contract_raw = contract_raw or existing["contract_raw"]
        if salary[0] is None and salary[1] is None:
            salary = (existing["salary_min"], existing["salary_max"], existing["salary_currency"], existing["salary_period"])
        tag_list = list(dict.fromkeys(_loads(existing["tags_json"], []) + tag_list))
        raw_fields = {**_loads(existing["raw_json"], {}), **{key: value for key, value in raw_fields.items() if value is not None}}
    tags = json.dumps(tag_list, ensure_ascii=False)
    raw_json = json.dumps(raw_fields, ensure_ascii=False, default=str)
    if existing is None:
        conn.execute(
            """
            INSERT INTO jobs (
                id, source, source_id, url, title, company, city, country,
                location_raw, work_mode_raw, contract_raw, salary_min, salary_max,
                salary_currency, salary_period, posted_at, first_seen_at, last_seen_at,
                description, description_sha, posting_lang, dedupe_key, canonical_id,
                tags_json, raw_json
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, NULL,
                ?, ?
            )
            """,
            (
                jid, raw.source, raw.source_id, raw.url, raw.title, raw.company, city, raw.country,
                raw.location_raw, raw.work_mode_raw, raw.contract_raw, raw.salary_min, raw.salary_max,
                raw.salary_currency, raw.salary_period, raw.posted_at, seen_at, seen_at,
                raw.description, description_sha, posting_lang, dedupe_key,
                tags, raw_json,
            ),
        )
        return True
    conn.execute(
        """
        UPDATE jobs SET
            last_seen_at = ?,
            url = ?,
            title = ?,
            company = ?,
            city = ?,
            country = ?,
            location_raw = ?,
            work_mode_raw = ?,
            contract_raw = ?,
            salary_min = ?,
            salary_max = ?,
            salary_currency = ?,
            salary_period = ?,
            posted_at = COALESCE(?, posted_at),
            description = CASE WHEN ? AND description_sha IS NOT ? THEN ? ELSE description END,
            description_sha = CASE WHEN ? AND description_sha IS NOT ? THEN ? ELSE description_sha END,
            posting_lang = CASE WHEN ? AND description_sha IS NOT ? THEN ? ELSE posting_lang END,
            dedupe_key = ?,
            tags_json = ?,
            raw_json = ?
        WHERE source = ? AND source_id = ?
        """,
        (
            seen_at,
            raw.url,
            raw.title,
            raw.company,
            city,
            raw.country,
            raw.location_raw,
            work_mode_raw,
            contract_raw,
            *salary,
            raw.posted_at,
            # A sighting without text (e.g. a search summary) never wipes a stored description.
            has_text, description_sha, raw.description,
            has_text, description_sha, description_sha,
            has_text, description_sha, posting_lang,
            dedupe_key,
            tags,
            raw_json,
            raw.source,
            raw.source_id,
        ),
    )
    return False


def _loads(value: str | None, default: Any) -> Any:
    try:
        loaded = json.loads(value) if value else default
    except ValueError:
        return default
    return loaded if isinstance(loaded, type(default)) else default


def start_run(conn: sqlite3.Connection, run_id: str, trigger: str, started_at: str) -> None:
    conn.execute(
        "INSERT INTO runs (run_id, started_at, trigger, status) VALUES (?, ?, ?, 'running')",
        (run_id, started_at, trigger),
    )


def finish_run(conn: sqlite3.Connection, run_id: str, status: str, finished_at: str) -> None:
    conn.execute(
        "UPDATE runs SET status = ?, finished_at = ? WHERE run_id = ?",
        (status, finished_at, run_id),
    )


def add_source_run(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    source: str,
    query: str,
    fetched: int,
    new: int,
    status: str,
    duration_ms: int | None,
    error: str | None,
) -> None:
    conn.execute(
        """
        INSERT INTO source_runs (run_id, source, query, fetched, new, status, duration_ms, error)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (run_id, source, query, fetched, new, status, duration_ms, error),
    )


def upsert_analysis(
    conn: sqlite3.Connection,
    *,
    job_id: str,
    rules: dict,
    llm: dict | None,
    llm_provider: str | None,
    llm_model: str | None,
    prompt_version: str | None,
    analysed_sha: str | None,
    stage: str | None,
    role_family: str | None,
    score: int,
    breakdown: dict,
    status: str,
    analysed_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO analysis (
            job_id, rules_json, llm_json, llm_provider, llm_model, prompt_version,
            analysed_sha, stage, role_family, score, breakdown_json, status, analysed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(job_id) DO UPDATE SET
            rules_json = excluded.rules_json,
            llm_json = excluded.llm_json,
            llm_provider = excluded.llm_provider,
            llm_model = excluded.llm_model,
            prompt_version = excluded.prompt_version,
            analysed_sha = excluded.analysed_sha,
            stage = excluded.stage,
            role_family = excluded.role_family,
            score = excluded.score,
            breakdown_json = excluded.breakdown_json,
            status = excluded.status,
            analysed_at = excluded.analysed_at
        """,
        (
            job_id,
            json.dumps(rules, ensure_ascii=False),
            json.dumps(llm, ensure_ascii=False) if llm is not None else None,
            llm_provider,
            llm_model,
            prompt_version,
            analysed_sha,
            stage,
            role_family,
            score,
            json.dumps(breakdown, ensure_ascii=False),
            status,
            analysed_at,
        ),
    )


def llm_calls_today(conn: sqlite3.Connection, day: str) -> int:
    row = conn.execute("SELECT calls FROM llm_usage WHERE day = ?", (day,)).fetchone()
    return int(row["calls"]) if row else 0


def add_llm_calls(conn: sqlite3.Connection, day: str, count: int = 1) -> int:
    conn.execute(
        """
        INSERT INTO llm_usage (day, calls) VALUES (?, ?)
        ON CONFLICT(day) DO UPDATE SET calls = calls + excluded.calls
        """,
        (day, count),
    )
    return llm_calls_today(conn, day)


def add_llm_call_rows(conn: sqlite3.Connection, day: str, job_id: str | None, calls: list[dict]) -> None:
    conn.executemany(
        """
        INSERT INTO llm_calls (ts, day, job_id, provider, model, answered, input_tokens, output_tokens, reasoning_tokens)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                utc_now(), day, job_id, call["provider"], call["model"], int(call["answered"]),
                call.get("input_tokens"), call.get("output_tokens"), call.get("reasoning_tokens"),
            )
            for call in calls
        ],
    )


def rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(sql, params).fetchall()]
