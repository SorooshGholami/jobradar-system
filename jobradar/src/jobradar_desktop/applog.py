"""The program's own log: one file a day, ``logs/app-YYYY-MM-DD.log``, the last 14 days kept.

The program runs with pythonw (no console), so this is where its errors go."""

from __future__ import annotations

import threading
from datetime import date, datetime, timedelta
from pathlib import Path

KEEP_DAYS = 14


class AppLog:
    def __init__(self, folder: Path, *, today=date.today, now=datetime.now) -> None:
        self._folder = folder
        self._today = today
        self._now = now
        self._lock = threading.Lock()
        self._pruned: date | None = None

    def __call__(self, level: str, text: str) -> None:
        day = self._today()
        line = f"{self._now():%Y-%m-%d %H:%M:%S} {level.upper():7} {text}\n"
        with self._lock:
            self._folder.mkdir(parents=True, exist_ok=True)
            with open(self._folder / f"app-{day:%Y-%m-%d}.log", "a", encoding="utf-8") as handle:
                handle.write(line)
            if self._pruned != day:
                self._pruned = day
                self._prune(day)

    def _prune(self, day: date) -> None:
        oldest = day - timedelta(days=KEEP_DAYS - 1)
        for path in self._folder.glob("app-*.log"):
            try:
                written = date.fromisoformat(path.stem[4:])
            except ValueError:
                continue
            if written < oldest:
                path.unlink(missing_ok=True)
