"""Start, watch and stop a `jobradar run` subprocess."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jobradar.config import AppConfig
from jobradar.db import connect
from jobradar.lock import RunLock
from jobradar.logging_setup import log_event
from jobradar.netcheck import country_ok
from jobradar.pipeline.run import (
    catch_up_due,
    daily_due,
    linkedin_retry_due,
    request_stop,
    schedule_state,
    trickle_due,
    trickle_state,
)
from jobradar.schedule import is_ready

# Two watch checks further apart than this (wall clock) mean the computer slept in between: the
# watch thread's sleep stands still while it does, so the first check after waking sees the gap.
WAKE_GAP = timedelta(minutes=5)


class RunInProgress(RuntimeError):
    pass


class PanelRunner:
    def __init__(self, config: AppConfig, starter=None, country_lookup=None, clock=None):
        self.config = config
        self._starter = starter or self._popen
        self._country_lookup = country_lookup
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        # When the computer came up: the panel starts at logon, wake and unlock (its keepalive
        # task), and a wake is also seen as a gap between two watch checks.
        self.came_up = self._clock()
        self._last_check: datetime | None = None
        self._ip_blocked = False
        self._lock = threading.Lock()
        self.proc = None
        self.events: list[dict] = []
        self.sources: dict[str, dict] = {}
        self.planned: list[str] = []
        self.summary: dict = {}
        self.trigger: str | None = None
        self.announced = False
        self._thread: threading.Thread | None = None

    def busy(self) -> bool:
        proc = self.proc
        if proc is not None and proc.poll() is None:
            return True
        probe = RunLock(self.config.lock_path)
        if not probe.acquire():
            return True
        probe.release()
        return False

    def start(self, trigger: str, sources: list[str] | None = None) -> None:
        if self.busy():
            raise RunInProgress("Run in progress")
        command = _command(trigger, sources)
        proc = self._starter(command)
        with self._lock:
            self.proc = proc
            self.events = []
            self.sources = {}
            self.planned = []
            self.summary = {}
            self.trigger = trigger
            self.announced = False
        self._thread = threading.Thread(target=self._read, args=(proc,), daemon=True)
        self._thread.start()

    def note_check(self, now: datetime | None = None) -> None:
        """Called at every watch check: a gap since the last one means the computer slept, so it
        came up again now."""
        now = now or self._clock()
        if self._last_check is not None and now - self._last_check > WAKE_GAP:
            self.came_up = now
            log_event("computer_woke", asleep_minutes=round((now - self._last_check).total_seconds() / 60))
        self._last_check = now

    def auto_start(self) -> str | None:
        """Start the daily run when it is due (once a day, startup_delay_minutes after the computer
        came up, 1.16.0), else a catch-up after an IP cut, else a LinkedIn tick when one is due,
        else a LinkedIn-only retry (when not trickling), only from the required country. One run
        at a time; nothing on a day off. Returns the trigger started, or None."""
        now = self._clock()
        self.note_check(now)
        self._write_trickle_state()
        self._write_schedule_state(now)
        if self.busy():
            return None
        came_up = self.came_up
        if self._due(lambda conn: daily_due(conn, self.config, now, came_up)):
            trigger, sources = "scheduler", None
        elif self._due(lambda conn: catch_up_due(conn, self.config, now, came_up)):
            trigger, sources = "catch_up", None
        elif self._due(lambda conn: trickle_due(conn, self.config, now, came_up)):
            trigger, sources = "trickle", ["linkedin"]
        elif is_ready(self.config, came_up, now) and self._due(lambda conn: linkedin_retry_due(conn, self.config.sources.linkedin, now)):
            trigger, sources = "retry", ["linkedin"]
        else:
            return None
        allowed, country = country_ok(self.config.run.required_country, self._country_lookup)
        if not allowed:
            # The run would only record itself as skipped; ask again at the next check.
            if not self._ip_blocked:
                log_event("auto_start_waiting_for_ip", trigger=trigger, country=country, required=self.config.run.required_country)
            self._ip_blocked = True
            return None
        self._ip_blocked = False
        self.start(trigger, sources=sources)
        return trigger

    def _write_state(self, name: str, build) -> None:
        """A state file for the observer (read only there); a status file must never stop the watch."""
        jobs = self.config.data_dir / "jobradar.db"
        if not jobs.exists():
            return
        try:
            conn = connect(jobs, wal=True)
            try:
                state = build(conn)
            finally:
                conn.close()
            target = self.config.data_dir / name
            temporary = target.with_suffix(".tmp")
            temporary.write_text(json.dumps(state), encoding="utf-8")
            temporary.replace(target)
        except Exception as exc:
            log_event("state_file_failed", file=name, error=type(exc).__name__)

    def _write_trickle_state(self) -> None:
        """LinkedIn's tick state: linkedin_trickle.json."""
        self._write_state("linkedin_trickle.json", lambda conn: trickle_state(conn, self.config, came_up=self.came_up))

    def _write_schedule_state(self, now: datetime) -> None:
        """The daily run's state: schedule_state.json (when the computer came up, the next start)."""
        self._write_state("schedule_state.json", lambda conn: schedule_state(conn, self.config, now, self.came_up))

    def _due(self, check) -> bool:
        jobs = self.config.data_dir / "jobradar.db"
        if not jobs.exists():
            return False
        conn = connect(jobs, wal=True)
        try:
            return check(conn)
        finally:
            conn.close()

    def stop(self) -> None:
        request_stop(self.config.data_dir)
        proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                os.kill(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def snapshot(self) -> dict:
        with self._lock:
            proc = self.proc
            active = proc is not None and proc.poll() is None
            return {
                "active": active,
                "trigger": self.trigger,
                "sources": dict(self.sources),
                "planned": list(self.planned),
                "events": list(self.events[-40:]),
                "summary": dict(self.summary),
                "finished": bool(self.summary) and not active,
                "announced": self.announced,
            }

    def _read(self, proc) -> None:
        stream = getattr(proc, "stderr", None)
        if stream is not None:
            log = self._run_log()
            for raw in stream:
                line = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
                line = line.strip()
                if not line:
                    continue
                if log is not None:
                    # Same file as the daily task: Run now and catch-up runs leave a record too.
                    # The run lock keeps two runs from writing at the same time.
                    try:
                        log.write(line + "\n")
                        log.flush()
                    except OSError:
                        log = None
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                with self._lock:
                    self.events.append(event)
                    if len(self.events) > 1000:  # a panel runs for weeks; only the last 40 are shown
                        del self.events[:-200]
                    if event.get("event") == "run_start":
                        self.planned = [str(source) for source in event.get("sources") or []]
                    if event.get("event") == "source_done":
                        self.sources[str(event.get("source"))] = event
                    if event.get("event") == "run_finished":
                        self.summary = event
            if log is not None:
                log.close()
        if hasattr(proc, "wait"):
            proc.wait()

    def _run_log(self):
        try:
            self.config.data_dir.mkdir(parents=True, exist_ok=True)
            return open(self.config.data_dir / "scheduler.log", "a", encoding="utf-8")
        except OSError:
            return None

    @staticmethod
    def _popen(command: list[str]):
        return subprocess.Popen(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )


def _command(trigger: str, sources: list[str] | None = None) -> list[str]:
    exe = Path(sys.executable).parent / "jobradar"
    base = [str(exe)] if exe.exists() else [sys.executable, "-m", "jobradar"]
    command = [*base, "run", "--trigger", trigger]
    if sources:
        command += ["--sources", ",".join(sources)]
    return command
