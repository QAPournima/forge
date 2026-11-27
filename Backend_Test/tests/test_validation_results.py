import json

import pytest

from lib.validation_results import ac, text_evidence, write_results


def test_write_results_produces_the_shared_backend_shape(tmp_path):
    path = tmp_path / "results.json"
    write_results(
        path, ticket_key="MES-5291", ticket_title="Legos webhook id", stage="staging", build="b1f821b",
        date="2026-10-05",
        acs=[ac("AC1", "data.id is the real id", "pass", "matches", [text_evidence("Webhook payload", '{"data": {"id": "x"}}')])],
    )
    data = json.loads(path.read_text())
    assert data["app"] == "backend" and data["tested_on"] == "API" and data["videos"] == []
    assert data["acs"][0]["evidence"][0]["kind"] == "text"
    assert set(data) == {"ticket_key", "ticket_title", "stage", "app", "build", "tested_on", "date",
                         "acs", "findings", "probes", "videos", "mr_url"}


def test_write_results_rejects_bad_input(tmp_path):
    with pytest.raises(ValueError, match="stage"):
        write_results(tmp_path / "r.json", ticket_key="K", ticket_title="t", stage="prod", build="b", date="d",
                      acs=[ac("AC1", "t", "pass", "a")])
    with pytest.raises(ValueError, match="at least one"):
        write_results(tmp_path / "r.json", ticket_key="K", ticket_title="t", stage="staging", build="b", date="d", acs=[])
    with pytest.raises(ValueError, match="status"):
        ac("AC1", "t", "ok", "a")


def test_env_target_reads_canary_variables(monkeypatch, tmp_path):
    from lib.validation_results import env_target
    monkeypatch.setenv("CANARY_STAGE", "staging")
    monkeypatch.setenv("CANARY_OUT_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("CANARY_MR_URL", "https://ci.example.com/mr/1")
    monkeypatch.setenv("CANARY_BUILD", "abc123")
    t = env_target()
    assert t == {"stage": "staging", "out_dir": str(tmp_path / "run"), "base_url": "",
                 "mr_url": "https://ci.example.com/mr/1", "build": "abc123"}


def test_env_target_defaults_when_unset(monkeypatch):
    from lib.validation_results import env_target
    for v in ("CANARY_STAGE", "CANARY_OUT_DIR", "CANARY_BASE_URL", "CANARY_MR_URL", "CANARY_BUILD"):
        monkeypatch.delenv(v, raising=False)
    assert env_target(default_stage="local", default_dir="/tmp/x")["out_dir"] == "/tmp/x"
    assert env_target()["stage"] == "local"


def _clear_canary_env(monkeypatch):
    for v in ("CANARY_STAGE", "CANARY_OUT_DIR", "CANARY_BASE_URL", "CANARY_MR_URL", "CANARY_BUILD"):
        monkeypatch.delenv(v, raising=False)


def _one_ac():
    from lib.validation_results import ac
    return [ac("AC1", "t", "pass", "a")]


def test_write_check_result_hand_run_writes_nothing(monkeypatch, tmp_path):
    from lib.validation_results import write_check_result
    _clear_canary_env(monkeypatch)
    monkeypatch.chdir(tmp_path)
    assert write_check_result(ticket_key="MES-1", ticket_title="t", acs=_one_ac()) is None
    assert list(tmp_path.iterdir()) == []


def test_write_check_result_writes_results_json_from_env(monkeypatch, tmp_path):
    from lib.validation_results import write_check_result
    out = tmp_path / "run" / "nested"
    monkeypatch.setenv("CANARY_STAGE", "staging")
    monkeypatch.setenv("CANARY_OUT_DIR", str(out))
    monkeypatch.setenv("CANARY_BUILD", "abc123")
    monkeypatch.setenv("CANARY_MR_URL", "https://ci.example.com/mr/1")
    path = write_check_result(ticket_key="MES-1", ticket_title="t", acs=_one_ac(), today="2026-10-06")
    assert path == out / "results.json"
    data = json.loads(path.read_text())
    assert (data["stage"], data["build"], data["mr_url"], data["date"]) == (
        "staging", "abc123", "https://ci.example.com/mr/1", "2026-10-06")
    assert data["ticket_key"] == "MES-1" and data["app"] == "backend"


def test_write_check_result_rejects_preview(monkeypatch, tmp_path):
    from lib.validation_results import write_check_result
    monkeypatch.setenv("CANARY_STAGE", "preview")
    monkeypatch.setenv("CANARY_OUT_DIR", str(tmp_path))
    with pytest.raises(ValueError, match="backend checks run against staging only"):
        write_check_result(ticket_key="MES-1", ticket_title="t", acs=_one_ac())
    assert not (tmp_path / "results.json").exists()


def test_write_check_result_defaults_to_staging_on_a_rerun(monkeypatch, tmp_path):
    from lib.validation_results import write_check_result
    _clear_canary_env(monkeypatch)
    monkeypatch.setenv("CANARY_OUT_DIR", str(tmp_path))
    path = write_check_result(ticket_key="MES-1", ticket_title="t", acs=_one_ac())
    assert json.loads(path.read_text())["stage"] == "staging"


def test_failed_ac_needs_steps_and_expected():
    with pytest.raises(ValueError, match="steps to reproduce"):
        ac("AC1", "t", "fail", "a")
    with pytest.raises(ValueError, match="steps to reproduce"):
        ac("AC1", "t", "fail", "a", steps=["s"])
    row = ac("AC1", "t", "fail", "a", steps=["s"], expected="e", preconditions="p")
    assert (row["steps"], row["expected"], row["preconditions"]) == (["s"], "e", "p")


def test_blocked_status_is_allowed():
    assert ac("AC1", "t", "blocked", "BLOCKED, setup did not reach the API")["status"] == "blocked"
