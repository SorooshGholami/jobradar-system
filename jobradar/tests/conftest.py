"""Shared fixtures. HOME points at a temp directory so tests never touch the real config."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    config_dir = tmp_path / ".config" / "jobradar"
    config_dir.mkdir(parents=True)
    example = yaml.safe_load((ROOT / "config" / "config.example.yaml").read_text(encoding="utf-8"))
    example["run"]["data_dir"] = str(tmp_path / "data")
    example["run"]["lock_file"] = str(tmp_path / "data" / "run.lock")
    example["run"]["required_country"] = ""  # tests never look up the real IP; IP tests inject a lookup
    # Existing single-country tests assume PL-only defaults; multi-country tests override countries explicitly.
    example["locations"]["countries"] = ["PL"]
    for name in ("hexjobs", "devitjobs", "arbeitnow", "jobtech", "cvee", "meetfrank", "relocateme", "eures", "indeed", "linkedin"):
        if name in example["sources"]:
            example["sources"][name]["delay_seconds"] = 0
    example["llm"]["enabled"] = False
    example["llm"]["requests_per_minute"] = 1000
    (config_dir / "config.yaml").write_text(yaml.safe_dump(example, allow_unicode=True), encoding="utf-8")
    profile_src = ROOT / "config" / "profile.yaml"
    if not profile_src.exists():
        profile_src = ROOT / "config" / "profile.example.yaml"
    shutil.copy(profile_src, config_dir / "profile.yaml")
    env = config_dir / ".env"
    env.write_text("GROQ_API_KEY=\nGEMINI_API_KEY=\n", encoding="utf-8")
    env.chmod(0o600)
    return tmp_path


@pytest.fixture
def loaded(home):
    from jobradar.config import load_config, load_profile

    return load_config(), load_profile()
