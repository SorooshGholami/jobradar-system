import os
import subprocess
import sys
from pathlib import Path

from jobradar.cli import main
from jobradar.config import load_config, load_profile
from jobradar.models import RawJob
from jobradar.pipeline.run import execute
from jobradar.sources.base import QueryOutcome

ROOT = Path(__file__).resolve().parents[1]


def _collector(status="ok"):
    def collect(queries, config, conn, stop_check):
        job = RawJob(
            source="indeed",
            source_id="1",
            url="https://example.test/1",
            title="Linux Administrator",
            company="Acme",
            city="Kraków",
            description="Linux and bash for a hybrid team in Kraków.",
        )
        return [QueryOutcome(query=queries[0], jobs=[job] if status == "ok" else [], status=status, error=None if status == "ok" else "429")]

    return collect


def test_exit_0_and_2(loaded):
    config, profile = loaded
    assert execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": _collector("ok")}) == 0
    assert execute(config, profile, no_llm=True, sources=["indeed"], collectors={"indeed": _collector("blocked")}) == 2


def test_exit_1_when_config_is_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert main(["run", "--no-llm"]) == 1


def test_exit_4_from_the_cli_process(home):
    config = load_config()
    profile = load_profile()
    held = subprocess.Popen(
        [sys.executable, "-c", "import time; from jobradar.lock import RunLock; from jobradar.config import load_config; lock = RunLock(load_config().lock_path); assert lock.acquire(); time.sleep(30)"],
        cwd=ROOT,
        env={**os.environ, "HOME": str(home), "PYTHONPATH": str(ROOT / "src")},
    )
    try:
        deadline = __import__("time").monotonic() + 5
        while __import__("time").monotonic() < deadline and not config.lock_path.exists():
            __import__("time").sleep(0.05)
        completed = subprocess.run(
            [sys.executable, "-m", "jobradar", "run", "--no-llm", "--sources", "indeed"],
            cwd=ROOT,
            env={**os.environ, "HOME": str(home), "PYTHONPATH": str(ROOT / "src")},
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 4, completed.stderr
    finally:
        held.terminate()
        held.wait(timeout=5)
    _ = profile
