import threading
from datetime import datetime, timedelta, timezone

from jobradar.backup import backup_both, backup_database
from jobradar.db import connect, migrate, start_run


def test_backup_is_consistent_while_a_writer_is_active(tmp_path):
    data = tmp_path / "data"
    jobs, _tracker = migrate(data)
    seed = connect(jobs, wal=True)
    start_run(seed, "seed", "cli", "2026-10-04T00:00:00+00:00")
    seed.commit()
    seed.close()
    stop = threading.Event()

    def writer():
        local = connect(jobs, wal=True)
        index = 0
        while not stop.is_set():
            start_run(local, f"run-{index}", "cli", "2026-10-04T00:00:00+00:00")
            local.commit()
            index += 1
        local.close()

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        destination = tmp_path / "copy.db"
        backup_database(jobs, destination)
    finally:
        stop.set()
        thread.join()
    check = connect(destination)
    assert check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert check.execute("SELECT count(*) AS n FROM runs").fetchone()["n"] >= 1
    check.close()


def test_only_keep_days_remain(tmp_path):
    data = tmp_path / "data"
    migrate(data)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for offset in range(9):
        backup_both(data, "UTC", 7, now=start + timedelta(days=offset))
    days = sorted(path.name for path in (data / "backups").iterdir() if path.is_dir())
    assert len(days) == 7
    assert days[0] == "2026-01-03"
    assert days[-1] == "2026-01-09"


def test_failed_backup_does_not_replace_a_good_one(tmp_path, monkeypatch):
    data = tmp_path / "data"
    jobs, _tracker = migrate(data)
    folder = data / "backups" / "2026-01-01"
    folder.mkdir(parents=True)
    good = folder / "jobradar.db"
    backup_database(jobs, good)
    original = good.read_bytes()

    def boom(*_args, **_kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr("jobradar.backup.sqlite3.connect", boom)
    try:
        backup_database(jobs, good)
    except RuntimeError:
        pass
    assert good.read_bytes() == original
