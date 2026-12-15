"""Jobs are kept while they are open (asked for on 2026-10-11, changed on 2026-10-12).

A role (every copy sharing a dedupe key: other boards, other cities) is deleted once none of its
copies is open any more, unless one of them has an application. Until 1.8.0 a role was deleted 3
days after it was found: on 2026-10-12 that had deleted 73 roles at >= 60 that were still listed
and not expired (thyssenkrupp, F5, SQUAD, VISA, Gcore, Air Space Intelligence ...). Deleted rows
are remembered in `forgotten` (source, id and dedupe key only, no post content) for
run.forget_days, so a board that lists the role again does not bring it back as a new job,
re-analysed and notified again.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

# Tracker statuses that keep a role: everything the user acted on, except hiding it.
KEPT_STATUSES = ("saved", "applied", "interview", "offer", "rejected")
# A delete this big leaves enough free pages to be worth a VACUUM.
VACUUM_AFTER_ROWS = 200
# Their search lists every open offer again on each run, so a copy no run listed for a few days is
# gone from its board. LinkedIn, Indeed, IranEstekhdam and E-Estekhdam are paginated/rolling feeds
# where open posts scroll off the first pages quickly, so their copies are kept for keep_jobs_days
# (or until their board expiry passes) instead.
RELISTED_SOURCES = ("hexjobs", "devitjobs", "cvee", "meetfrank", "relocateme")


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _expires(raw_json: str | None) -> str:
    try:
        return str((json.loads(raw_json or "{}") or {}).get("expires_at") or "")
    except (ValueError, AttributeError):
        return ""


def _last_listed(conn: sqlite3.Connection, source: str) -> str | None:
    """Start of the newest run in which the source listed offers. Unseen time counts from it, not
    from now, so days without a run (laptop off, VPN down) delete nothing."""
    row = conn.execute(
        "SELECT max(r.started_at) FROM source_runs s JOIN runs r ON r.run_id = s.run_id "
        "WHERE s.source = ? AND s.status = 'ok' AND s.fetched > 0",
        (source,),
    ).fetchone()
    return row[0] if row else None


def _keys_for_ids(conn: sqlite3.Connection, job_ids: list[str]) -> set[str]:
    keys: set[str] = set()
    for start in range(0, len(job_ids), 500):
        chunk = job_ids[start : start + 500]
        keys |= {
            row[0]
            for row in conn.execute(f"SELECT DISTINCT dedupe_key FROM jobs WHERE id IN ({','.join('?' for _ in chunk)})", chunk)
        }
    return keys


def purge_old_jobs(
    conn: sqlite3.Connection,
    tracker: sqlite3.Connection,
    *,
    keep_days: int,
    unseen_days: int,
    forget_days: int,
    now: datetime | None = None,
    dry_run: bool = False,
) -> dict:
    """Delete dismissed roles and roles none of whose copies is open, and drop forgotten entries
    older than forget_days (0 = do not remember deleted roles). The caller commits.

    A copy is open while its board expiry (Hexjobs) has not passed and: for relisted boards
    (hexjobs / pracuj / devitjobs), a run listed it within unseen_days before the source's newest
    listing; for other boards, it was posted or first found within keep_days. keep_days 0 skips
    age-based expiry while still purging roles the user dismissed (status 'hidden')."""
    moment = now or datetime.now(timezone.utc)
    result = {"deleted_roles": 0, "deleted_rows": 0, "forgotten_dropped": 0}
    marks = ",".join("?" for _ in KEPT_STATUSES)
    tracked = [row[0] for row in tracker.execute(f"SELECT job_id FROM applications WHERE status IN ({marks})", KEPT_STATUSES)]
    kept_keys = _keys_for_ids(conn, tracked)
    hidden = [row[0] for row in tracker.execute("SELECT job_id FROM applications WHERE status = 'hidden'")]
    dismissed_keys = _keys_for_ids(conn, hidden) - kept_keys
    expired_keys: set[str] = set()
    if keep_days > 0:
        today = moment.astimezone(timezone.utc).date().isoformat()
        age_cutoff = _stamp(moment - timedelta(days=keep_days))
        # Cap zombie catalog listings (e.g. 2021 devitjobs posts or 60-day-old olx.pl listings
        # without an expiry date) even when the board still returns them in search results.
        max_post_cutoff = _stamp(moment - timedelta(days=max(keep_days * 2, 30)))
        max_no_expiry_cutoff = _stamp(moment - timedelta(days=max(keep_days * 3, 45)))
        listed_cutoff = {}
        for source in RELISTED_SOURCES:
            newest = _last_listed(conn, source)
            if newest:
                listed_cutoff[source] = _stamp(datetime.fromisoformat(newest) - timedelta(days=unseen_days))
        open_keys, all_keys = set(), set()
        for row in conn.execute("SELECT dedupe_key, source, posted_at, first_seen_at, last_seen_at, raw_json FROM jobs"):
            all_keys.add(row["dedupe_key"])
            expires = _expires(row["raw_json"])
            if expires and expires[:10] < today:
                continue
            if row["source"] in RELISTED_SOURCES:
                if row["posted_at"] and row["posted_at"][:10] < max_post_cutoff[:10]:
                    continue
                if not expires and not row["posted_at"] and row["first_seen_at"] < max_no_expiry_cutoff:
                    continue
                cutoff = listed_cutoff.get(row["source"])
                # Never listed in a successful run yet: only the expiry can end it.
                if cutoff is None or (row["last_seen_at"] or row["first_seen_at"]) >= cutoff:
                    open_keys.add(row["dedupe_key"])
            else:
                # The board's posting date (what a card shows) or, if earlier or missing, when
                # JobRadar first found it. Both start with YYYY-MM-DD.
                found = min(row["first_seen_at"], row["posted_at"] or row["first_seen_at"])
                if found >= age_cutoff:
                    open_keys.add(row["dedupe_key"])
        expired_keys = all_keys - open_keys - kept_keys
    old_keys = sorted(expired_keys | dismissed_keys)
    result["deleted_roles"] = len(old_keys)
    for key in old_keys:
        copies = conn.execute("SELECT id, source, source_id FROM jobs WHERE dedupe_key = ?", (key,)).fetchall()
        result["deleted_rows"] += len(copies)
        if dry_run:
            continue
        if forget_days > 0:
            conn.executemany(
                "INSERT OR REPLACE INTO forgotten (source, source_id, dedupe_key, forgotten_at) VALUES (?, ?, ?, ?)",
                [(row["source"], row["source_id"], key, _stamp(moment)) for row in copies],
            )
        conn.execute("DELETE FROM analysis WHERE job_id IN (SELECT id FROM jobs WHERE dedupe_key = ?)", (key,))
        conn.execute("DELETE FROM jobs WHERE dedupe_key = ?", (key,))
    # Also prune expired individual copies inside still-open groups (e.g. an October pracuj.pl URL
    # superseded by a December repost) so dead links never linger or stay canonical.
    if keep_days > 0:
        today = moment.astimezone(timezone.utc).date().isoformat()
        tracked_set = set(tracked)
        expired_copies = [
            row
            for row in conn.execute("SELECT id, source, source_id, dedupe_key, raw_json FROM jobs")
            if row["id"] not in tracked_set and (exp := _expires(row["raw_json"])) and exp[:10] < today
        ]
        if expired_copies:
            from jobradar.pipeline.dedupe import assign_canonical

            touched_keys = set()
            for row in expired_copies:
                # Never delete the last remaining copy of a kept (applied) role.
                if row["dedupe_key"] in kept_keys:
                    remaining = conn.execute(
                        "SELECT count(*) FROM jobs WHERE dedupe_key = ? AND id != ?", (row["dedupe_key"], row["id"])
                    ).fetchone()[0]
                    if remaining == 0:
                        continue
                result["deleted_rows"] += 1
                if dry_run:
                    continue
                if forget_days > 0:
                    # Remember only this dead (source, source_id), NOT the role's dedupe_key, so
                    # future fresh reposts of the same role are not dropped by skip_forgotten.
                    conn.execute(
                        "INSERT OR REPLACE INTO forgotten (source, source_id, dedupe_key, forgotten_at) VALUES (?, ?, '', ?)",
                        (row["source"], row["source_id"], _stamp(moment)),
                    )
                conn.execute("DELETE FROM analysis WHERE job_id = ?", (row["id"],))
                conn.execute("DELETE FROM jobs WHERE id = ?", (row["id"],))
                touched_keys.add(row["dedupe_key"])
            if touched_keys and not dry_run:
                assign_canonical(conn, touched_keys, today=today)
    if forget_days > 0:
        cutoff = _stamp(moment - timedelta(days=forget_days))
        result["forgotten_dropped"] = conn.execute("SELECT count(*) FROM forgotten WHERE forgotten_at < ?", (cutoff,)).fetchone()[0]
        if not dry_run:
            conn.execute("DELETE FROM forgotten WHERE forgotten_at < ?", (cutoff,))
    return result


def compact(conn: sqlite3.Connection) -> bool:
    """VACUUM after a big delete so the file (and every backup copy) shrinks. Needs no open
    transaction; a busy database is left for the next run. In WAL mode VACUUM writes the new
    pages to the WAL, so the file shrinks only after a checkpoint (after the first real purge the
    database stayed at 21 MB with a 20 MB WAL; the checkpoint took it to 2.6 MB)."""
    try:
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return True
    except sqlite3.OperationalError:
        return False


def skip_forgotten(conn: sqlite3.Connection, source: str, source_id: str, dedupe_key: str) -> bool:
    """True when a collected row belongs to a role deleted by retention (same id or same role).

    A new id of such a role (another city or board) is remembered too, with the role's time so it
    expires with it: otherwise its detail page was fetched again on every run (skip_detail_ids)
    and dropped here each time."""
    stamp = conn.execute(
        "SELECT min(forgotten_at) FROM forgotten WHERE (source = ? AND source_id = ?) OR (dedupe_key != '' AND dedupe_key = ?)",
        (source, source_id, dedupe_key),
    ).fetchone()[0]
    if stamp is None:
        return False
    conn.execute(
        "INSERT OR IGNORE INTO forgotten (source, source_id, dedupe_key, forgotten_at) VALUES (?, ?, ?, ?)",
        (source, source_id, dedupe_key, stamp),
    )
    return True
