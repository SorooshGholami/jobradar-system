"""One-off (2026-10-12): bring back roles that the 3-day rule (1.6.0-1.7.0) deleted while they were
still open, from a daily backup, with their stored analyses. Dry run unless --apply.

"Still open" is decided by the 1.8.0 retention rule itself (jobradar.retention.purge_old_jobs) on a
temporary copy of the backup that also holds the live runs, so the newest listings count. Their
`forgotten` entries are removed, so the next runs see them as stored jobs, not as new ones.
Run `jobradar rescore` afterwards (dedupe keys, canonical rows, scores).

    .venv/bin/python tools/restore_open_roles.py ~/.local/share/jobradar/backups/2026-10-11/jobradar.db [--apply]
"""

from __future__ import annotations

import argparse
import collections
import sqlite3
import tempfile
from pathlib import Path

from jobradar.config import load_config
from jobradar.db import connect, migrate
from jobradar.retention import purge_old_jobs


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("backup", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    config = load_config()
    jobs_path, tracker_path = migrate(config.data_dir)
    live = connect(jobs_path, wal=True)
    tracker = connect(tracker_path)
    with tempfile.TemporaryDirectory() as tmp:
        copy_path = Path(tmp) / "backup.db"
        source = sqlite3.connect(f"file:{args.backup.expanduser()}?mode=ro", uri=True)
        target = sqlite3.connect(copy_path)
        source.backup(target)
        target.close()
        source.close()
        old = connect(copy_path)
        old.execute("ATTACH DATABASE ? AS live", (str(jobs_path),))  # read only: runs / source_runs
        old.execute("INSERT OR IGNORE INTO main.runs SELECT * FROM live.runs")
        old.execute("INSERT INTO main.source_runs SELECT * FROM live.source_runs WHERE run_id NOT IN (SELECT run_id FROM main.source_runs)")
        old.commit()
        old.execute("DETACH DATABASE live")
        before = old.execute("SELECT count(*) FROM jobs").fetchone()[0]
        purge_old_jobs(old, tracker, keep_days=config.run.keep_jobs_days, unseen_days=config.run.keep_unseen_days, forget_days=0)
        old.commit()
        live_ids = {row[0] for row in live.execute("SELECT id FROM jobs")}
        rows = [dict(row) for row in old.execute("SELECT * FROM jobs") if row["id"] not in live_ids]
        ids = [row["id"] for row in rows]
        analyses = [dict(row) for row in old.execute("SELECT * FROM analysis") if row["job_id"] in set(ids)]
        keys = {row["dedupe_key"] for row in rows}
        canonical = {row["id"] for row in rows if row["canonical_id"] is None}
        scores = [item["score"] or 0 for item in analyses if item["job_id"] in canonical]
        stale = sum(
            1 for item in analyses
            if item["job_id"] in canonical and item["status"] != "skipped" and item["llm_json"]
            and item["prompt_version"] != config.llm.prompt_version
        )
        still_open = old.execute("SELECT count(*) FROM jobs").fetchone()[0]
        print(f"backup rows {before}, open under the 1.8.0 rule {still_open}, already in the live DB {still_open - len(rows)}")
        print(f"to restore: {len(keys)} roles, {len(rows)} rows, {len(analyses)} analyses; by source {dict(collections.Counter(r['source'] for r in rows))}")
        print(f"canonical scores (old scoring): >= 70 {sum(s >= 70 for s in scores)}, >= 60 {sum(s >= 60 for s in scores)}, >= 50 {sum(s >= 50 for s in scores)}")
        print(f"stored LLM results from an older prompt (refreshed by the daily runs): {stale}")
        if not args.apply:
            print("dry run: nothing changed (add --apply)")
            return 0
        job_columns = [row[1] for row in live.execute("PRAGMA table_info(jobs)")]
        analysis_columns = [row[1] for row in live.execute("PRAGMA table_info(analysis)")]
        for table, columns, items in (("jobs", job_columns, rows), ("analysis", analysis_columns, analyses)):
            names = [name for name in columns if items and name in items[0]]
            live.executemany(
                f"INSERT OR IGNORE INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
                [tuple(item[name] for name in names) for item in items],
            )
        live.executemany("DELETE FROM forgotten WHERE source = ? AND source_id = ?", [(row["source"], row["source_id"]) for row in rows])
        live.executemany("DELETE FROM forgotten WHERE dedupe_key = ?", [(key,) for key in keys])
        live.commit()
        print(f"restored {len(rows)} rows and {len(analyses)} analyses; now run `jobradar rescore`")
        old.close()
    live.close()
    tracker.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
