"""Read jobs (read-only) and write the application tracker."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from jobradar.db import connect, connect_ro, utc_now
from jobradar.sources.jobspy_source import RETRY_QUERY

# "saved" is no longer offered in the panel (2026-10-11); "hidden" is used for dismissed roles.
STATUSES = ("new", "saved", "applied", "interview", "offer", "rejected", "hidden")
PIPELINE = ("applied", "interview", "offer", "rejected")


class Store:
    def __init__(self, jobs_path: Path, tracker_path: Path):
        self.jobs_path = Path(jobs_path)
        self.tracker_path = Path(tracker_path)
        # NiceGUI builds a page on a worker thread, so the connections outlive the thread that opened them.
        self.jobs = connect_ro(self.jobs_path, check_same_thread=False)
        self.tracker = connect(self.tracker_path, check_same_thread=False)
        self._cache: tuple[tuple[int, int], list[dict]] | None = None

    def close(self) -> None:
        self.jobs.close()
        self.tracker.close()

    def _version(self) -> tuple[int, int]:
        # data_version changes when another connection (a collection run) commits to the jobs DB;
        # total_changes counts this panel's own tracker writes.
        return self.jobs.execute("PRAGMA data_version").fetchone()[0], self.tracker.total_changes

    def canonical_jobs(self) -> list[dict]:
        """All canonical jobs with analysis and tracker state, rebuilt only when a database changed.

        Building takes ~60 ms for ~1000 jobs and every filter change asks for it."""
        version = self._version()
        if self._cache is None or self._cache[0] != version:
            self._cache = (version, self._build_canonical_jobs())
        return list(self._cache[1])

    def _build_canonical_jobs(self) -> list[dict]:
        job_rows = [dict(row) for row in self.jobs.execute(
            """
            SELECT id, source, source_id, url, title, company, city, country, location_raw,
                   posted_at, first_seen_at, last_seen_at, description, posting_lang,
                   dedupe_key, tags_json, raw_json
            FROM jobs
            WHERE canonical_id IS NULL
            """
        )]
        from datetime import datetime, timezone

        today = datetime.now(timezone.utc).date().isoformat()
        siblings: dict[str, list[dict]] = {}
        last_seen: dict[str, str] = {}
        since: dict[str, str] = {}
        for row in self.jobs.execute(
            "SELECT id, source, url, dedupe_key, canonical_id, posted_at, first_seen_at, last_seen_at, raw_json FROM jobs"
        ):
            key = row["dedupe_key"]
            exp = _loads(row["raw_json"]).get("expires_at")
            siblings.setdefault(key, []).append(
                {
                    "source": row["source"],
                    "url": row["url"],
                    "id": row["id"],
                    "last_seen_at": row["last_seen_at"] or row["first_seen_at"] or "",
                    "expires_at": exp,
                    "expired": bool(exp and str(exp)[:10] < today),
                }
            )
            # A role is still live while any of its copies (other board, other city) is seen.
            if row["last_seen_at"] and row["last_seen_at"] > last_seen.get(key, ""):
                last_seen[key] = row["last_seen_at"]
            # ... and dates from its earliest copy: posted on the board or first found, whichever
            # is earlier (the same age the retention in jobradar.retention uses).
            stamps = [stamp for stamp in (row["posted_at"], row["first_seen_at"]) if stamp]
            if stamps and (key not in since or min(stamps) < since[key]):
                since[key] = min(stamps)
        # Prefer active (non-expired) copies first, then newest last_seen_at so "Open on <host>"
        # always opens the newest live listing rather than an expired earlier posting.
        for copies in siblings.values():
            copies.sort(key=lambda item: item["last_seen_at"], reverse=True)
            copies.sort(key=lambda item: 1 if item["expired"] else 0)
        analysis = {
            row["job_id"]: dict(row)
            for row in self.jobs.execute(
                "SELECT job_id, rules_json, llm_json, stage, role_family, score, breakdown_json, status FROM analysis"
            )
        }
        applications = {
            row["job_id"]: dict(row)
            for row in self.tracker.execute("SELECT * FROM applications")
        }
        merged = []
        for job in job_rows:
            info = analysis.get(job["id"], {})
            application = _group_application(job["id"], siblings.get(job["dedupe_key"], []), applications)
            rules = _loads(info.get("rules_json"))
            llm = _loads(info.get("llm_json"))
            breakdown = _loads(info.get("breakdown_json"))
            job.update(
                {
                    "score": info.get("score", 0) or 0,
                    "stage": info.get("stage") or rules.get("stage") or "none",
                    "role_family": info.get("role_family"),
                    "rules": rules,
                    "llm": llm,
                    "breakdown": breakdown,
                    "analysis_status": info.get("status"),
                    "status": application.get("status", "new"),
                    "cv_version": application.get("cv_version"),
                    "applied_at": application.get("applied_at"),
                    "next_action": application.get("next_action"),
                    "next_action_date": application.get("next_action_date"),
                    "notes": application.get("notes"),
                    "sources": siblings.get(job["dedupe_key"], []),
                    "tags": _loads(job.get("tags_json"), []),
                    "last_seen_at": last_seen.get(job["dedupe_key"]) or job.get("last_seen_at"),
                    "role_since": since.get(job["dedupe_key"]) or job.get("first_seen_at"),
                    "expires_at": _loads(job.pop("raw_json", None)).get("expires_at"),
                }
            )
            merged.append(job)
        return merged

    def set_status(
        self,
        job_id: str,
        status: str,
        *,
        note: str | None = None,
        cv_version: str | None = None,
        applied_at: str | None = None,
        next_action: str | None = None,
        next_action_date: str | None = None,
        notes: str | None = None,
    ) -> None:
        if status not in STATUSES:
            raise ValueError(f"Unknown status: {status}")
        job_id = self._tracked_id(job_id)
        current = self.tracker.execute("SELECT * FROM applications WHERE job_id = ?", (job_id,)).fetchone()
        previous = current["status"] if current else None
        now = utc_now()
        if current is None:
            self.tracker.execute(
                """
                INSERT INTO applications (
                    job_id, status, cv_version, applied_at, next_action, next_action_date, notes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (job_id, status, cv_version, applied_at, next_action, next_action_date, notes, now),
            )
        else:
            self.tracker.execute(
                """
                UPDATE applications SET
                    status = ?,
                    cv_version = COALESCE(?, cv_version),
                    applied_at = COALESCE(?, applied_at),
                    next_action = COALESCE(?, next_action),
                    next_action_date = COALESCE(?, next_action_date),
                    notes = COALESCE(?, notes),
                    updated_at = ?
                WHERE job_id = ?
                """,
                (status, cv_version, applied_at, next_action, next_action_date, notes, now, job_id),
            )
        self.tracker.execute(
            "INSERT INTO events (job_id, at, from_state, to_state, note) VALUES (?, ?, ?, ?, ?)",
            (job_id, now, previous, status, note),
        )
        self.tracker.commit()

    def save_notes(
        self,
        job_id: str,
        *,
        notes: str = "",
        next_action: str | None = None,
        next_action_date: str | None = None,
    ) -> None:
        """Update interview/application notes and optional follow-up action for a role."""
        job_id = self._tracked_id(job_id)
        current = self.tracker.execute("SELECT * FROM applications WHERE job_id = ?", (job_id,)).fetchone()
        now = utc_now()
        clean_notes = notes.strip()
        clean_action = next_action.strip() if next_action is not None else None
        clean_date = next_action_date.strip() if next_action_date is not None else None
        if current is None:
            self.tracker.execute(
                """
                INSERT INTO applications (
                    job_id, status, cv_version, applied_at, next_action, next_action_date, notes, updated_at
                ) VALUES (?, 'new', NULL, NULL, ?, ?, ?, ?)
                """,
                (job_id, clean_action, clean_date, clean_notes, now),
            )
        else:
            self.tracker.execute(
                """
                UPDATE applications SET
                    notes = ?,
                    next_action = CASE WHEN ? IS NOT NULL THEN ? ELSE next_action END,
                    next_action_date = CASE WHEN ? IS NOT NULL THEN ? ELSE next_action_date END,
                    updated_at = ?
                WHERE job_id = ?
                """,
                (clean_notes, clean_action, clean_action, clean_date, clean_date, now, job_id),
            )
        self.tracker.commit()

    def _tracked_id(self, job_id: str) -> str:
        """The id that holds this role's application. A role's copies (other board, other city)
        share a dedupe key, and the canonical copy can change when a higher-priority board posts
        the same role later; the application stays on the copy it was first saved on."""
        if self.tracker.execute("SELECT 1 FROM applications WHERE job_id = ?", (job_id,)).fetchone():
            return job_id
        copies = [
            row["id"]
            for row in self.jobs.execute(
                "SELECT id FROM jobs WHERE dedupe_key = (SELECT dedupe_key FROM jobs WHERE id = ?)", (job_id,)
            )
        ]
        if copies:
            marks = ",".join("?" for _ in copies)
            row = self.tracker.execute(
                f"SELECT job_id FROM applications WHERE job_id IN ({marks}) ORDER BY updated_at DESC LIMIT 1", copies
            ).fetchone()
            if row:
                return row["job_id"]
        return job_id

    def applications_csv(self) -> str:
        jobs = {}
        for job in self.canonical_jobs():
            for copy in job.get("sources") or []:
                jobs[copy["id"]] = job  # an application may sit on any copy of the role
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["job_id", "title", "company", "city", "country", "score", "status", "cv_version", "applied_at", "next_action", "next_action_date", "notes"])
        for row in self.tracker.execute("SELECT * FROM applications WHERE status != 'hidden' ORDER BY updated_at"):
            job = jobs.get(row["job_id"], {})
            writer.writerow([
                row["job_id"], job.get("title"), job.get("company"), job.get("city"), job.get("country"), job.get("score"),
                row["status"], row["cv_version"], row["applied_at"], row["next_action"], row["next_action_date"], row["notes"],
            ])
        return buffer.getvalue()

    def daily_new(self, days: int = 30) -> list[dict]:
        return [dict(row) for row in self.jobs.execute(
            """
            SELECT substr(first_seen_at, 1, 10) AS day, source, count(*) AS n
            FROM jobs
            WHERE first_seen_at >= date('now', ?)
            GROUP BY day, source
            ORDER BY day
            """,
            (f"-{int(days)} days",),
        )]

    def recent_runs(self, limit: int = 7) -> list[dict]:
        run_rows = [dict(row) for row in self.jobs.execute(
            """
            SELECT run_id, started_at, finished_at, trigger, status
            FROM runs
            ORDER BY started_at DESC
            LIMIT ?
            """,
            (limit,),
        )]
        for run in run_rows:
            run["sources"] = [dict(row) for row in self.jobs.execute(
                """
                SELECT source, query, fetched, new, status, error, duration_ms
                FROM source_runs WHERE run_id = ?
                ORDER BY source, query
                """,
                (run["run_id"],),
            )]
        return run_rows

    def counts(self) -> dict:
        jobs = self.canonical_jobs()
        by_status: dict[str, int] = {}
        for job in jobs:
            by_status[job["status"]] = by_status.get(job["status"], 0) + 1
        applied = sum(by_status.get(name, 0) for name in ("applied", "interview", "offer", "rejected"))
        responded = by_status.get("interview", 0) + by_status.get("offer", 0)
        rate = (responded / applied) if applied else 0
        return {"by_status": by_status, "applied": applied, "response_rate": rate, "jobs": len(jobs)}


SOURCE_NAMES = {
    "hexjobs": "Hexjobs",
    "devitjobs": "DevITjobs / GermanTech",
    "arbeitnow": "Arbeitnow",
    "jobtech": "JobTech SE",
    "cvee": "CV.ee",
    "meetfrank": "MeetFrank",
    "relocateme": "Relocate.me",
    "eures": "EURES",
    "iranestekhdam": "IranEstekhdam",
    "eestekhdam": "E-Estekhdam",
    "indeed": "Indeed",
    "linkedin": "LinkedIn",
}

SOURCE_COUNTRIES = {
    "hexjobs": "PL · DE · NL",
    "devitjobs": "NL · DE",
    "arbeitnow": "DE",
    "jobtech": "SE",
    "cvee": "EE",
    "meetfrank": "PL · NL · DE · EE · SE",
    "relocateme": "PL · NL · DE · EE · SE",
    "eures": "NL · DE · EE",
    "iranestekhdam": "IR",
    "eestekhdam": "IR",
    "indeed": "PL · NL · DE · SE",
    "linkedin": "PL · NL · DE · EE · SE",
}


def run_reason(run: dict) -> str:
    """Why a run is partial or failed, in a few words from its source rows ("" for an ok run).
    He saw "partial" twice on 2026-10-13 and had to ask: an internet drop, then a LinkedIn 429."""
    if run.get("status") not in ("partial", "failed"):
        return ""
    by_source: dict[str, list[dict]] = {}
    for row in run.get("sources") or []:
        by_source.setdefault(row["source"], []).append(row)
    reasons: list[str] = []
    no_ip: list[str] = []
    for source, rows in by_source.items():
        name = SOURCE_NAMES.get(source, source)
        if any(row.get("error") == "ip_check_failed" for row in rows):
            no_ip.append(name)
            continue
        left = [row for row in rows if row["status"] != "ok" and row.get("error") not in ("disabled", "trickle")]
        if not left:
            continue
        # LinkedIn's job page retry (1.15.0) is not a search: it counts toward neither number.
        searches = [row for row in rows if row["query"] != RETRY_QUERY]
        left_searches = [row for row in left if row["query"] != RETRY_QUERY]
        whole = len(rows) == 1 and rows[0]["query"] == "*"
        if any(row["status"] == "blocked" for row in rows):
            blocked_by_rate = any("429" in (row.get("error") or "") for row in rows)
            what = "rate limited (429)" if blocked_by_rate else "blocked"
        elif any(row["status"] == "error" for row in rows):
            what = "failed" if whole else "had errors"
        else:
            what = "stopped"
        counts = f", {len(left_searches)} of {len(searches)} searches not done" if left_searches and not whole else ""
        reasons.append(f"{name} {what}{counts}")
    if no_ip:
        reasons.append(f"{' and '.join(no_ip)} not run (IP check failed)")
    if not reasons and run["status"] == "partial":
        # No source row says why: the run was stopped, or the IP check before the LLM failed.
        reasons.append("LLM step cut short")
    return "; ".join(reasons)


def find_job(jobs: list[dict], job_id: str) -> dict | None:
    """The canonical job for an id from a link (/?job=<id>): its own id or any copy's (the same
    role on another board or in another city)."""
    for job in jobs:
        if job["id"] == job_id or any(item.get("id") == job_id for item in job.get("sources") or []):
            return job
    return None


def filter_jobs(
    jobs: list[dict],
    *,
    region="",
    stage="",
    min_score=0,
    country="",
    language="",
    city="",
    polish="",
    contract="",
    source="",
    within_days=0,
    status="",
    text="",
    now=None,
    stale_days=0,
    include_stale=False,
    hide_tracked=False,
) -> list[dict]:
    """stale_days: hide new jobs not seen for that many days (0 = off). Expired jobs
    (expires_at before today) are hidden too, unless include_stale. Jobs in the
    pipeline (applied, ...) are never hidden this way. hide_tracked: leave out jobs in the
    pipeline unless `status` asks for one (the Inbox: an applied job moves to Pipeline)."""
    from datetime import datetime, timezone

    moment = now or datetime.now(timezone.utc)
    query = (text or "").casefold().strip()
    chosen = []
    for job in jobs:
        if job.get("status") == "hidden" and status != "hidden":
            continue
        if hide_tracked and not status and job.get("status") in PIPELINE:
            continue
        if not include_stale and job.get("status", "new") == "new" and _is_stale(job, stale_days, moment):
            continue
        if stage and job.get("stage") != stage:
            continue
        if (job.get("score") or 0) < (min_score or 0):
            continue
        if country:
            if (job.get("country") or "").upper() != country.upper():
                continue
        elif region == "europe" and (job.get("country") or "").upper() == "IR":
            continue
        elif region == "iran" and (job.get("country") or "").upper() != "IR":
            continue
        if language == "en_post" and job.get("posting_lang") != "en":
            continue
        if language == "en_ok" and not _english_friendly(job):
            continue
        if city and city.casefold() not in (job.get("city") or "").casefold():
            continue
        if polish and (job.get("rules") or {}).get("polish") != polish:
            continue
        if contract and (job.get("rules") or {}).get("contract") != contract:
            continue
        if source and source not in {item["source"] for item in job.get("sources") or []}:
            continue
        if status and job.get("status") != status:
            continue
        if query and query not in f"{job.get('title') or ''} {job.get('company') or ''}".casefold():
            continue
        if within_days:
            stamp = job.get("posted_at") or job.get("first_seen_at")
            if not stamp or not _within(stamp, within_days, moment):
                continue
        chosen.append(job)
    chosen.sort(key=lambda job: (job.get("score") or 0, job.get("posted_at") or job.get("first_seen_at") or ""), reverse=True)
    return chosen


def _english_friendly(job: dict) -> bool:
    """True for English-language postings with no required local or third language."""
    if job.get("posting_lang") != "en":
        return False
    rules = job.get("rules") or {}
    llm = job.get("llm") or {}
    polish = llm.get("polish") or rules.get("polish")
    if polish in ("required", "implied_by_language"):
        return False
    if rules.get("implied_local_language") or rules.get("other_languages_title") or rules.get("other_languages_text"):
        return False
    for item in llm.get("other_languages") or []:
        if isinstance(item, dict) and item.get("required") is True:
            lang = str(item.get("language") or "").strip().casefold()
            if lang and not lang.startswith(("english", "persian", "farsi")):
                return False
    return True


def _is_stale(job: dict, stale_days: int, moment) -> bool:
    expires = str(job.get("expires_at") or "")[:10]
    if expires and expires < moment.date().isoformat():
        return True
    seen = job.get("last_seen_at")
    return bool(stale_days and seen and not _within(seen, stale_days, moment))


def is_new(job: dict, days: int, now=None) -> bool:
    """The role (its earliest copy) was posted or found within `days`; 0 = never new."""
    from datetime import datetime, timezone

    if days <= 0:
        return False
    return _within(job.get("role_since") or job.get("first_seen_at") or "", days, now or datetime.now(timezone.utc))


def _within(stamp: str, days: int, moment) -> bool:
    from datetime import datetime, timezone

    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (moment - parsed).total_seconds() <= days * 86400


def _group_application(job_id: str, copies: list[dict], applications: dict[str, dict]) -> dict:
    """The application of this role: on the canonical copy, else the latest one on another copy."""
    if job_id in applications:
        return applications[job_id]
    found = [applications[copy["id"]] for copy in copies if copy["id"] in applications]
    return max(found, key=lambda item: item.get("updated_at") or "") if found else {}


def _loads(value, default=None):
    if not value:
        return {} if default is None else default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return {} if default is None else default
