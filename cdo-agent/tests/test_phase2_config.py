import shutil
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from cdo_agent.config import ConfigError, Phase2Settings, load_config
from tests.conftest import make_config
from tests.test_config import ENV, REPO, _root


def _load(tmp_path, monkeypatch, mutate=None):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    if mutate:
        path = root / "config" / "settings.yaml"
        data = yaml.safe_load(path.read_text())
        mutate(data)
        path.write_text(yaml.safe_dump(data))
    return load_config(root)


def test_phase2_is_off_by_default_in_code_and_in_settings(cfg, tmp_path, monkeypatch):
    assert cfg.phase2.enabled is False and cfg.phase2.repos == {}     # make_config knows nothing about phase2
    c = _load(tmp_path, monkeypatch)
    assert c.phase2.enabled is False
    assert set(c.phase2.repos) >= {"hydra", "messaging"}
    assert (c.phase2.max_files, c.phase2.max_lines, c.phase2.keep_days) == (15, 600, 7)


def test_repo_block_is_parsed_to_commands(tmp_path, monkeypatch):
    c = _load(tmp_path, monkeypatch)
    h = c.phase2.repos["hydra"]
    assert h.project == "example/group/app" and h.default_branch == "main"
    assert h.install == ("pnpm", "install", "--frozen-lockfile")
    assert ("test", ("pnpm", "--filter", "aw-web", "exec", "vitest", "run")) in h.checks
    assert "{files}" in h.test_one and h.local_run["command"] and h.check_kind == "frontend"
    assert c.phase2.repos["messaging"].check_kind == "backend"
    assert any("lock" in g for g in h.guarded) and any("migrations" in g for g in h.guarded)


def test_fix_steps_have_models_and_caps(tmp_path, monkeypatch):
    c = _load(tmp_path, monkeypatch)
    want = {"fix_plan": ("claude-sonnet-5-5", "medium", 1), "fix": ("claude-sonnet-5-5", "high", 6),
            "fix_deep": ("claude-opus-5-5", "high", 7), "fix_rework": ("claude-sonnet-5-5", "medium", 2),
            "canary_promote": ("claude-sonnet-5-5", "medium", 2)}
    for step, (model, effort, cap) in want.items():
        assert c.model_for(step) == (model, effort) and c.step_cap(step) == cap


def test_an_older_settings_file_without_the_fix_steps_still_loads(tmp_path, monkeypatch):
    def drop(d):
        d.pop("phase2", None)
        for k in ("fix_plan", "fix", "fix_deep", "fix_rework", "canary_promote"):
            d["models"].pop(k, None)
            d["step_caps_usd"].pop(k, None)
    c = _load(tmp_path, monkeypatch, drop)
    assert c.phase2.enabled is False and c.step_cap("fix") == 6.0
    assert c.model_for("fix_plan")[0] == "claude-sonnet-5-5" and c.model_for("fix_deep")[0] == "claude-sonnet-5-5"


def test_a_repo_without_a_gitlab_project_is_refused(tmp_path, monkeypatch):
    with pytest.raises(ConfigError, match="phase2.repos.hydra: set `project`"):
        _load(tmp_path, monkeypatch, lambda d: d["phase2"]["repos"]["hydra"].pop("project"))


def test_enabled_must_be_a_bool(tmp_path, monkeypatch):
    with pytest.raises(ConfigError, match="phase2.enabled must be true or false"):
        _load(tmp_path, monkeypatch, lambda d: d["phase2"].update(enabled="yes"))


def test_enabled_can_be_switched_on(tmp_path, monkeypatch):
    assert _load(tmp_path, monkeypatch, lambda d: d["phase2"].update(enabled=True)).phase2.enabled is True


def test_qodo_settings_have_defaults_and_expand_the_binary(tmp_path, monkeypatch):
    for sub in "abc":
        (tmp_path / sub).mkdir()
    c = _load(tmp_path / "a", monkeypatch)
    assert c.phase2.qodo_enabled is True and c.phase2.qodo_timeout_minutes == 10
    assert c.phase2.qodo_binary == str(Path("~/.qodo/bin/qodo").expanduser())
    c = _load(tmp_path / "b", monkeypatch, lambda d: d["phase2"].update(qodo_enabled=False, qodo_timeout_minutes=3, qodo_binary="~/q"))
    assert (c.phase2.qodo_enabled, c.phase2.qodo_timeout_minutes) == (False, 3) and c.phase2.qodo_binary == str(Path("~/q").expanduser())
    with pytest.raises(ConfigError):
        _load(tmp_path / "c", monkeypatch, lambda d: d["phase2"].update(qodo_enabled="no"))
