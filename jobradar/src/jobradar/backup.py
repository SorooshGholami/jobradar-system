"""SQLite online backups. A failed copy never replaces a good one."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


def backup_database(source: Path, destination: Path) -> None:
    """Copy source with the SQLite backup API and replace destination only after integrity_check."""
    if not source.exists():
        raise FileNotFoundError(f"Database does not exist: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".partial")
    if temporary.exists():
        temporary.unlink()
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    dst = sqlite3.connect(temporary)
    try:
        src.backup(dst)
        dst.commit()
    finally:
        dst.close()
        src.close()
    check = sqlite3.connect(temporary)
    try:
        row = check.execute("PRAGMA integrity_check").fetchone()
    finally:
        check.close()
    if row is None or row[0] != "ok":
        temporary.unlink(missing_ok=True)
        raise RuntimeError(f"Backup failed integrity_check: {source.name}")
    temporary.replace(destination)


def backup_both(data_dir: Path, timezone: str, keep: int, now: datetime | None = None) -> Path:
    zone = ZoneInfo(timezone)
    moment = now.astimezone(zone) if now else datetime.now(zone)
    day = moment.strftime("%Y-%m-%d")
    folder = data_dir / "backups" / day
    for name in ("jobradar.db", "tracker.db"):
        source = data_dir / name
        if source.exists():
            backup_database(source, folder / name)
    prune_backups(data_dir / "backups", keep)
    return folder


def prune_backups(backups_dir: Path, keep: int) -> None:
    if not backups_dir.exists():
        return
    days = sorted(path for path in backups_dir.iterdir() if path.is_dir() and _is_day(path.name))
    extra = days[:-keep] if keep > 0 else days
    for old in extra:
        for child in old.iterdir():
            child.unlink()
        old.rmdir()


def _is_day(name: str) -> bool:
    parts = name.split("-")
    return len(parts) == 3 and all(part.isdigit() for part in parts)


def latest_backup(data_dir: Path) -> Path | None:
    root = data_dir / "backups"
    if not root.exists():
        return None
    days = sorted((path for path in root.iterdir() if path.is_dir() and _is_day(path.name)), reverse=True)
    return days[0] if days else None
