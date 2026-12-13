"""Run the JobRadar program's tests (tests/desktop) with the Windows Python of its venv.

    %USERPROFILE%\\.jobradar-desktop\\venv\\Scripts\\python.exe tools\\desktop_tests.py [pytest args]

From WSL, through interop (the repository is read over \\\\wsl.localhost):

    /mnt/c/Users/<you>/.jobradar-desktop/venv/Scripts/python.exe "$(wslpath -w tools/desktop_tests.py)"

Needs pytest in that venv (``-m pip install pytest``; desktop-app.ps1 does not install it).
Writes nothing into the repository: no bytecode, no pytest cache, and not tests/conftest.py
(it needs the collector's packages, which the Windows venv does not have).
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "src"))

import pytest  # noqa: E402

TESTS = ROOT / "tests" / "desktop"
sys.exit(
    pytest.main(
        ["-q", "-p", "no:cacheprovider", f"--rootdir={TESTS}", f"--confcutdir={TESTS}", "-c", str(TESTS / "pytest.ini"), str(TESTS)]
        + sys.argv[1:]
    )
)
