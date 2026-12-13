"""Command line entry point. Logs go to stderr as JSON lines. Exit codes: 0, 1, 2, 3 (IP not in
run.required_country, nothing sent), 4."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone

from jobradar import __version__
from jobradar.backup import backup_both
from jobradar.config import load_config, load_dotenv, load_profile
from jobradar.db import connect, migrate, rows
from jobradar.logging_setup import log_event
from jobradar.netcheck import country_ok, ip_country
from jobradar.retention import VACUUM_AFTER_ROWS, compact, purge_old_jobs
from jobradar.pipeline.run import (
    _analyse,
    _queries_for,
    execute,
    rescore_all,
    skip_detail_ids,
    stop_requested,
)
from jobradar.sources.arbeitnow import collect_arbeitnow
from jobradar.sources.base import QueryOutcome
from jobradar.sources.cvee import collect_cvee
from jobradar.sources.devitjobs import collect_devitjobs
from jobradar.sources.eures import collect_eures
from jobradar.sources.eestekhdam import collect_eestekhdam
from jobradar.sources.hexjobs import collect_hexjobs
from jobradar.sources.iranestekhdam import collect_iranestekhdam
from jobradar.sources.jobspy_source import collect_jobspy
from jobradar.sources.jobtech import collect_jobtech
from jobradar.sources.meetfrank import collect_meetfrank
from jobradar.sources.relocateme import collect_relocateme


def _print_jobs(outcomes: list[QueryOutcome]) -> None:
    for outcome in outcomes:
        for job in outcome.jobs:
            print(
                json.dumps(
                    {
                        "source": job.source,
                        "source_id": job.source_id,
                        "title": job.title,
                        "company": job.company,
                        "city": job.city,
                        "country": job.country,
                        "url": job.url,
                        "posted_at": job.posted_at,
                        "status": outcome.status,
                        "description": job.description,
                    },
                    ensure_ascii=False,
                    default=str,
                )
            )
        if outcome.status != "ok":
            print(json.dumps({"query": outcome.query, "status": outcome.status, "error": outcome.error}, ensure_ascii=False))


def _collect(args, config, conn) -> int:
    name = args.source
    if name == "indeed":
        queries = [args.query] if args.query else _queries_for("indeed", config)
        outcomes = collect_jobspy(name, queries, config, limit=args.limit, dry_run=args.dry_run)
    elif name == "linkedin":
        queries = [args.query] if args.query else _queries_for("linkedin", config, conn)
        outcomes = collect_jobspy(
            name, queries, config, limit=args.limit, dry_run=args.dry_run,
            known_ids=set() if args.dry_run else skip_detail_ids(conn, "linkedin"),
        )
    elif name == "hexjobs":
        queries = [args.query] if args.query else _queries_for("hexjobs", config)
        outcomes = collect_hexjobs(
            queries,
            config,
            known_slugs=set() if args.dry_run else skip_detail_ids(conn, "hexjobs"),
            limit=args.limit,
        )
    elif name == "devitjobs":
        queries = [args.query] if args.query else _queries_for("devitjobs", config)
        outcomes = collect_devitjobs(queries, config, limit=args.limit)
    elif name == "arbeitnow":
        queries = [args.query] if args.query else _queries_for("arbeitnow", config)
        outcomes = collect_arbeitnow(queries, config, limit=args.limit)
    elif name == "jobtech":
        queries = [args.query] if args.query else _queries_for("jobtech", config)
        outcomes = collect_jobtech(queries, config, limit=args.limit)
    elif name == "cvee":
        queries = [args.query] if args.query else _queries_for("cvee", config)
        outcomes = collect_cvee(
            queries,
            config,
            known_ids=set() if args.dry_run else skip_detail_ids(conn, "cvee"),
            limit=args.limit,
        )
    elif name == "meetfrank":
        queries = [args.query] if args.query else _queries_for("meetfrank", config)
        outcomes = collect_meetfrank(queries, config, limit=args.limit)
    elif name == "relocateme":
        queries = [args.query] if args.query else _queries_for("relocateme", config)
        outcomes = collect_relocateme(
            queries,
            config,
            known_ids=set() if args.dry_run else skip_detail_ids(conn, "relocateme"),
            limit=args.limit,
        )
    elif name == "eures":
        queries = [args.query] if args.query else _queries_for("eures", config, conn)
        outcomes = collect_eures(queries, config, limit=args.limit)
    elif name == "iranestekhdam":
        queries = [args.query] if args.query else _queries_for("iranestekhdam", config, conn)
        outcomes = collect_iranestekhdam(
            queries,
            config,
            known_ids=set() if args.dry_run else skip_detail_ids(conn, "iranestekhdam"),
        )
    elif name == "eestekhdam":
        queries = [args.query] if args.query else _queries_for("eestekhdam", config, conn)
        outcomes = collect_eestekhdam(
            queries,
            config,
            known_ids=set() if args.dry_run else skip_detail_ids(conn, "eestekhdam"),
        )
    else:
        log_event("fatal", error=f"Unknown source: {name}")
        return 1
    _print_jobs(outcomes)
    if args.dry_run:
        return 0 if all(item.status == "ok" for item in outcomes) else 2
    from jobradar.pipeline.dedupe import assign_canonical
    from jobradar.pipeline.run import _store_jobs

    keys = set()
    for outcome in outcomes:
        _inserted, touched, _forgotten = _store_jobs(conn, config, outcome.jobs)
        keys.update(touched)
    if keys:
        assign_canonical(conn, keys)
    conn.commit()
    return 0 if all(item.status == "ok" for item in outcomes) else 2


def _health(conn, days: int) -> int:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    run_rows = rows(
        conn,
        "SELECT run_id, started_at, finished_at, trigger, status FROM runs WHERE started_at >= ? ORDER BY started_at DESC",
        (since,),
    )
    print(f"runs (last {days} days)")
    print(f"{'started':<22} {'trigger':<12} {'status':<10} run_id")
    for row in run_rows:
        print(f"{row['started_at']:<22} {row['trigger']:<12} {row['status']:<10} {row['run_id']}")
    print()
    print(f"{'source':<12} {'status':<10} {'fetched':>8} {'new':>6} query")
    source_rows = rows(
        conn,
        """
        SELECT s.source, s.query, s.fetched, s.new, s.status, s.error
        FROM source_runs s
        JOIN runs r ON r.run_id = s.run_id
        WHERE r.started_at >= ?
        ORDER BY r.started_at DESC, s.source
        """,
        (since,),
    )
    for row in source_rows:
        print(f"{row['source']:<12} {row['status']:<10} {row['fetched']:>8} {row['new']:>6} {row['query']}")
        if row.get("error"):
            print(f"    error: {row['error']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jobradar", description=f"JobRadar {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="collect, analyse, score and back up")
    run.add_argument("--no-llm", action="store_true")
    run.add_argument("--sources", help="comma-separated: hexjobs,devitjobs,arbeitnow,jobtech,cvee,meetfrank,relocateme,eures,iranestekhdam,eestekhdam,indeed,linkedin")
    run.add_argument("--trigger", default="cli", choices=["scheduler", "panel", "catch_up", "retry", "trickle", "cli"])

    collect = sub.add_parser("collect", help="collect one source")
    collect.add_argument("--source", required=True)
    collect.add_argument("--query")
    collect.add_argument("--limit", type=int)
    collect.add_argument("--dry-run", action="store_true")

    analyse = sub.add_parser("analyze", help="rules and optional LLM on canonical jobs")
    analyse.add_argument("--limit", type=int)
    analyse.add_argument("--no-llm", action="store_true")

    sub.add_parser("rescore", help="recompute scores without calling an LLM")

    health = sub.add_parser("health", help="recent runs and per-source counts")
    health.add_argument("--days", type=int, default=7)

    db = sub.add_parser("db", help="database commands")
    db_sub = db.add_subparsers(dest="db_command", required=True)
    db_sub.add_parser("migrate", help="create the schema")

    sub.add_parser("backup", help="back up both databases now")

    purge = sub.add_parser("purge", help="delete roles that are no longer open (see run.keep_unseen_days / keep_jobs_days; applied ones stay)")
    purge.add_argument("--dry-run", action="store_true", help="only count what would be deleted")

    notify = sub.add_parser("notify", help="Windows toast for jobs first seen in the last hours")
    notify.add_argument("--hours", type=float, default=24)
    notify.add_argument("--min-score", type=int)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        load_dotenv()
        if args.command == "db" and args.db_command == "migrate":
            config = load_config()
            migrate(config.data_dir)
            log_event("migrated", data_dir=str(config.data_dir))
            return 0
        config = load_config()
        if args.command == "backup":
            migrate(config.data_dir)
            folder = backup_both(config.data_dir, config.run.timezone, config.run.backups_keep)
            log_event("backup", path=str(folder))
            print(folder)
            return 0
        if args.command == "notify":
            from jobradar.notify import notify_new_jobs

            jobs, _tracker = migrate(config.data_dir)
            conn = connect(jobs, wal=True)
            try:
                since = (datetime.now(timezone.utc) - timedelta(hours=args.hours)).isoformat(timespec="seconds")
                count = notify_new_jobs(
                    conn,
                    since,
                    min_score=args.min_score if args.min_score is not None else config.notify.min_score,
                    max_listed=config.notify.max_listed,
                    url=f"http://{config.panel.host}:{config.panel.port}/",
                )
                print(count)
                return 0
            finally:
                conn.close()
        if args.command == "purge":
            jobs, tracker_path = migrate(config.data_dir)
            conn = connect(jobs, wal=True)
            tracker = connect(tracker_path)
            try:
                result = purge_old_jobs(
                    conn, tracker, keep_days=config.run.keep_jobs_days, unseen_days=config.run.keep_unseen_days,
                    forget_days=config.run.forget_days, dry_run=args.dry_run,
                )
                if not args.dry_run:
                    conn.commit()
                    if result["deleted_rows"] >= VACUUM_AFTER_ROWS:
                        compact(conn)
                    log_event("jobs_purged", **result)
                verb = "would delete" if args.dry_run else "deleted"
                print(f"{verb} {result['deleted_roles']} role(s), {result['deleted_rows']} row(s); "
                      f"forgotten entries dropped: {result['forgotten_dropped']}")
                return 0
            finally:
                conn.close()
                tracker.close()
        if args.command == "health":
            jobs, _tracker = migrate(config.data_dir)
            conn = connect(jobs, wal=True)
            try:
                return _health(conn, args.days)
            finally:
                conn.close()
        if args.command == "collect" or (args.command == "analyze" and not args.no_llm):
            # `run` checks inside execute(); these two go online directly.
            allowed, country = country_ok(config.run.required_country, ip_country)
            if not allowed:
                log_event("ip_check_failed", command=args.command, country=country, required=config.run.required_country)
                print(f"Public IP country is {country or 'unknown'}, not {config.run.required_country}: nothing was sent.", file=sys.stderr)
                return 3
        profile = load_profile()
        if args.command == "run":
            selected = [part.strip() for part in args.sources.split(",")] if args.sources else None
            return execute(
                config,
                profile,
                trigger=args.trigger,
                sources=selected,
                no_llm=args.no_llm,
                install_signals=True,
            )
        if args.command == "rescore":
            jobs, _tracker = migrate(config.data_dir)
            conn = connect(jobs, wal=True)
            try:
                count = rescore_all(conn, config, profile)
                conn.commit()
                log_event("rescored", jobs=count)
                print(count)
                return 0
            finally:
                conn.close()
        if args.command == "analyze":
            jobs, _tracker = migrate(config.data_dir)
            conn = connect(jobs, wal=True)
            try:
                analysed, high = _analyse(
                    conn,
                    config,
                    profile,
                    use_llm=not args.no_llm,
                    stop_check=lambda: stop_requested(config.data_dir, __import__("threading").Event()),
                    limit=args.limit,
                )
                conn.commit()
                log_event("analyzed", jobs=analysed, scored_ge_70=high)
                print(analysed)
                return 0
            finally:
                conn.close()
        if args.command == "collect":
            jobs, _tracker = migrate(config.data_dir)
            conn = connect(jobs, wal=True)
            try:
                return _collect(args, config, conn)
            finally:
                conn.close()
        log_event("fatal", error=f"Unknown command {args.command}")
        return 1
    except FileNotFoundError as exc:
        log_event("fatal", error=str(exc))
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        log_event("fatal", error=f"{type(exc).__name__}: {exc}"[:500])
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
