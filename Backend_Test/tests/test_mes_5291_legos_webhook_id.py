from unittest.mock import patch

from lib.webhook_receiver import WebhookNotReceivedError
from checks.mes_5291_legos_webhook_id import run

ENV = {
    "STAGING_LEGOS_COMPANY_ID": "999999",
    "STAGING_LEGOS_LINE_ID": "111111",
    "STAGING_TEST_DESTINATION_NUMBER": "+15550001003",
}


@patch.dict("os.environ", ENV)
@patch("checks.mes_5291_legos_webhook_id.get_webhook_payload")
@patch("checks.mes_5291_legos_webhook_id.send_message")
@patch("checks.mes_5291_legos_webhook_id.list_request_ids")
def test_run_passes_when_webhook_id_matches_real_message_id(mock_list_ids, mock_send, mock_get_payload):
    mock_list_ids.return_value = set()
    mock_send.return_value = "real-msg-id"
    mock_get_payload.return_value = ({"data": {"id": "real-msg-id"}}, 1)

    result = run()

    assert result.splitlines()[0] == "MES-5291 check: PASS"


@patch.dict("os.environ", ENV)
@patch("checks.mes_5291_legos_webhook_id.get_webhook_payload")
@patch("checks.mes_5291_legos_webhook_id.send_message")
@patch("checks.mes_5291_legos_webhook_id.list_request_ids")
def test_run_fails_when_webhook_id_is_synthetic(mock_list_ids, mock_send, mock_get_payload):
    mock_list_ids.return_value = set()
    mock_send.return_value = "real-msg-id"
    mock_get_payload.return_value = (
        {"data": {"id": "575969fe-f66c-4fd9-a509-5daa62b36f1c_111111_15559876543"}},
        1,
    )

    result = run()

    assert result.splitlines()[0] == "MES-5291 check: FAIL"


@patch.dict("os.environ", ENV)
@patch("checks.mes_5291_legos_webhook_id.get_webhook_payload")
@patch("checks.mes_5291_legos_webhook_id.send_message")
@patch("checks.mes_5291_legos_webhook_id.list_request_ids")
def test_run_fails_when_webhook_never_arrives(mock_list_ids, mock_send, mock_get_payload):
    mock_list_ids.return_value = set()
    mock_send.return_value = "real-msg-id"
    mock_get_payload.side_effect = WebhookNotReceivedError(
        "No new webhook payload captured within 60s."
    )

    result = run()

    assert result.splitlines()[0] == "MES-5291 check: FAIL"
    assert "captured within" in result


@patch.dict("os.environ", ENV)
@patch("checks.mes_5291_legos_webhook_id.get_webhook_payload")
@patch("checks.mes_5291_legos_webhook_id.send_message")
@patch("checks.mes_5291_legos_webhook_id.list_request_ids")
def test_run_warns_when_multiple_webhooks_captured(mock_list_ids, mock_send, mock_get_payload):
    mock_list_ids.return_value = set()
    mock_send.return_value = "real-msg-id"
    mock_get_payload.return_value = ({"data": {"id": "real-msg-id"}}, 2)

    result = run()

    assert result.splitlines()[0] == "MES-5291 check: PASS"
    assert "WARNING" in result
    assert "2 new webhook requests" in result


def _run_with_out_dir(monkeypatch, tmp_path, mock_list_ids, mock_send, mock_get_payload, payload_id):
    import json
    mock_list_ids.return_value = set()
    mock_send.return_value = "real-msg-id"
    mock_get_payload.return_value = ({"data": {"id": payload_id}}, 1)
    monkeypatch.setenv("CANARY_STAGE", "staging")
    monkeypatch.setenv("CANARY_OUT_DIR", str(tmp_path))
    result = run()
    return result, json.loads((tmp_path / "results.json").read_text())


@patch.dict("os.environ", ENV)
@patch("checks.mes_5291_legos_webhook_id.get_webhook_payload")
@patch("checks.mes_5291_legos_webhook_id.send_message")
@patch("checks.mes_5291_legos_webhook_id.list_request_ids")
def test_run_writes_passing_ac_when_out_dir_set(mock_list_ids, mock_send, mock_get_payload, monkeypatch, tmp_path):
    result, data = _run_with_out_dir(monkeypatch, tmp_path, mock_list_ids, mock_send, mock_get_payload, "real-msg-id")

    assert result.splitlines()[0] == "MES-5291 check: PASS"
    assert data["ticket_key"] == "MES-5291"
    assert data["acs"][0]["ac_id"] == "AC1" and data["acs"][0]["status"] == "pass"
    assert "real-msg-id" in data["acs"][0]["evidence"][0]["text"]


@patch.dict("os.environ", ENV)
@patch("checks.mes_5291_legos_webhook_id.get_webhook_payload")
@patch("checks.mes_5291_legos_webhook_id.send_message")
@patch("checks.mes_5291_legos_webhook_id.list_request_ids")
def test_run_writes_failing_ac_when_id_is_synthetic(mock_list_ids, mock_send, mock_get_payload, monkeypatch, tmp_path):
    result, data = _run_with_out_dir(monkeypatch, tmp_path, mock_list_ids, mock_send, mock_get_payload, "uuid_111111_1555")

    assert result.splitlines()[0] == "MES-5291 check: FAIL"
    assert data["acs"][0]["status"] == "fail"
    assert data["acs"][0]["actual"] in result
    assert data["acs"][0]["steps"] and data["acs"][0]["expected"]  # a failed AC says how to reproduce it


@patch.dict("os.environ", ENV)
@patch("checks.mes_5291_legos_webhook_id.get_webhook_payload")
@patch("checks.mes_5291_legos_webhook_id.send_message")
@patch("checks.mes_5291_legos_webhook_id.list_request_ids")
def test_run_writes_nothing_on_hand_run(mock_list_ids, mock_send, mock_get_payload, monkeypatch, tmp_path):
    for v in ("CANARY_STAGE", "CANARY_OUT_DIR"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.chdir(tmp_path)
    mock_list_ids.return_value = set()
    mock_send.return_value = "real-msg-id"
    mock_get_payload.return_value = ({"data": {"id": "real-msg-id"}}, 1)

    run()

    assert list(tmp_path.iterdir()) == []


@patch.dict("os.environ", ENV)
@patch("checks.mes_5291_legos_webhook_id.send_message")
@patch("checks.mes_5291_legos_webhook_id.list_request_ids")
def test_run_writes_failing_ac_when_the_api_call_raises(mock_list_ids, mock_send, monkeypatch, tmp_path):
    import json
    monkeypatch.setenv("CANARY_STAGE", "staging")
    monkeypatch.setenv("CANARY_OUT_DIR", str(tmp_path))
    mock_list_ids.return_value = set()
    mock_send.side_effect = RuntimeError("HTTP 500")

    result = run()

    assert result.splitlines()[0] == "MES-5291 check: FAIL"
    data = json.loads((tmp_path / "results.json").read_text())
    assert data["acs"][0]["status"] == "fail"
    assert "RuntimeError: HTTP 500" in data["acs"][0]["actual"]


@patch.dict("os.environ", ENV)
@patch("checks.mes_5291_legos_webhook_id.send_message")
@patch("checks.mes_5291_legos_webhook_id.list_request_ids")
def test_preview_rerun_is_refused_before_anything_is_sent(mock_list_ids, mock_send, monkeypatch, tmp_path):
    import pytest
    monkeypatch.setenv("CANARY_STAGE", "preview")
    monkeypatch.setenv("CANARY_OUT_DIR", str(tmp_path))
    with pytest.raises(ValueError, match="staging only"):
        run()
    mock_send.assert_not_called()
    mock_list_ids.assert_not_called()
