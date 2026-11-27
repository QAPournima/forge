from unittest.mock import patch

from checks.public_api_send_roundtrip import run

ENV = {
    "STAGING_TWILIO_COMPANY_ID": "327019",
    "STAGING_TWILIO_LINE_ID": "51325",
    "STAGING_TWILIO_TEST_DESTINATION_NUMBER": "+15550001001",
}


@patch.dict("os.environ", ENV)
@patch("checks.public_api_send_roundtrip.get_webhook_payload")
@patch("checks.public_api_send_roundtrip.list_request_ids")
@patch("checks.public_api_send_roundtrip.send_native_message")
@patch("checks.public_api_send_roundtrip.send_message")
def test_run_passes_when_both_paths_get_a_webhook(
    mock_send, mock_send_native, mock_list_ids, mock_get_payload
):
    mock_send.return_value = "msg-proxy"
    mock_send_native.return_value = "msg-native"
    mock_list_ids.return_value = set()
    mock_get_payload.return_value = ({"data": {"id": "msg-proxy"}}, 1)

    result = run("twilio")

    assert result.splitlines()[0] == "twilio roundtrip: PASS"
    assert "[proxy] PASS" in result
    assert "[native] PASS" in result


@patch.dict("os.environ", ENV)
@patch("checks.public_api_send_roundtrip.get_webhook_payload")
@patch("checks.public_api_send_roundtrip.list_request_ids")
@patch("checks.public_api_send_roundtrip.send_native_message")
@patch("checks.public_api_send_roundtrip.send_message")
def test_run_fails_when_a_webhook_never_arrives(
    mock_send, mock_send_native, mock_list_ids, mock_get_payload
):
    from lib.webhook_receiver import WebhookNotReceivedError

    mock_send.return_value = "msg-proxy"
    mock_send_native.return_value = "msg-native"
    mock_list_ids.return_value = set()
    mock_get_payload.side_effect = WebhookNotReceivedError("No new webhook payload captured within 60s.")

    result = run("twilio")

    assert result.splitlines()[0] == "twilio roundtrip: FAIL"
    assert "[proxy] FAIL" in result
    assert "[native] FAIL" in result


@patch.dict("os.environ", ENV)
@patch("checks.public_api_send_roundtrip.get_webhook_payload")
@patch("checks.public_api_send_roundtrip.list_request_ids")
@patch("checks.public_api_send_roundtrip.send_native_message")
@patch("checks.public_api_send_roundtrip.send_message")
def test_run_passes_a_matcher_selecting_each_sends_own_message_id(
    mock_send, mock_send_native, mock_list_ids, mock_get_payload
):
    mock_send.return_value = "msg-proxy"
    mock_send_native.return_value = "msg-native"
    mock_list_ids.return_value = set()
    mock_get_payload.return_value = ({"data": {"id": "msg-proxy"}}, 1)

    run("twilio")

    expected_ids = ["msg-proxy", "msg-native"]
    calls = mock_get_payload.call_args_list
    assert len(calls) == len(expected_ids)
    for call, own_message_id in zip(calls, expected_ids):
        matcher = call.kwargs["matcher"]
        assert matcher({"data": {"id": own_message_id}}) is True
        assert matcher({"data": {"id": "some-other-message"}}) is False


@patch.dict("os.environ", ENV)
@patch("checks.public_api_send_roundtrip.get_webhook_payload")
@patch("checks.public_api_send_roundtrip.list_request_ids")
@patch("checks.public_api_send_roundtrip.send_native_message")
@patch("checks.public_api_send_roundtrip.send_message")
def test_run_warns_when_multiple_webhooks_captured(
    mock_send, mock_send_native, mock_list_ids, mock_get_payload
):
    mock_send.return_value = "msg-proxy"
    mock_send_native.return_value = "msg-native"
    mock_list_ids.return_value = set()
    mock_get_payload.return_value = ({"data": {"id": "msg-proxy"}}, 2)

    result = run("twilio")

    assert result.splitlines()[0] == "twilio roundtrip: PASS"
    assert "WARNING" in result
    assert "2 new webhook requests" in result


def _results(tmp_path):
    import json

    return json.loads((tmp_path / "results.json").read_text())


@patch.dict("os.environ", {**ENV, "CANARY_OUT_DIR": ""})
@patch("checks.public_api_send_roundtrip.get_webhook_payload")
@patch("checks.public_api_send_roundtrip.list_request_ids")
@patch("checks.public_api_send_roundtrip.send_native_message")
@patch("checks.public_api_send_roundtrip.send_message")
def test_run_writes_results_json_when_out_dir_set(mock_send, mock_native, mock_ids, mock_get, tmp_path):
    mock_send.return_value, mock_native.return_value = "m1", "m2"
    mock_ids.return_value = set()
    mock_get.return_value = ({"data": {"id": "m1"}}, 1)

    with patch.dict("os.environ", {"CANARY_OUT_DIR": str(tmp_path)}):
        run("twilio")

    data = _results(tmp_path)
    assert data["app"] == "backend" and data["stage"] == "staging"
    assert [a["status"] for a in data["acs"]] == ["pass", "pass"]


@patch.dict("os.environ", ENV)
@patch("checks.public_api_send_roundtrip.get_webhook_payload")
@patch("checks.public_api_send_roundtrip.list_request_ids")
@patch("checks.public_api_send_roundtrip.send_native_message")
@patch("checks.public_api_send_roundtrip.send_message")
def test_failed_path_is_a_fail_row_with_repro_steps(mock_send, mock_native, mock_ids, mock_get, tmp_path):
    from lib.webhook_receiver import WebhookNotReceivedError

    mock_send.return_value, mock_native.return_value = "m1", "m2"
    mock_ids.return_value = set()
    mock_get.side_effect = WebhookNotReceivedError("none")

    with patch.dict("os.environ", {"CANARY_OUT_DIR": str(tmp_path)}):
        run("twilio")

    rows = _results(tmp_path)["acs"]
    assert all(r["status"] == "fail" and r["steps"] and r["expected"] for r in rows)


def test_missing_env_is_a_reported_failure_not_a_crash(tmp_path):
    from checks.public_api_send_roundtrip import run_carriers

    with patch.dict("os.environ", {"CANARY_OUT_DIR": str(tmp_path)}, clear=True):
        text = run_carriers(["twilio"])

    assert text.splitlines()[0].endswith("FAIL")
    row = _results(tmp_path)["acs"][0]
    assert row["status"] == "fail" and "STAGING_TWILIO_COMPANY_ID" in row["actual"]


@patch.dict("os.environ", {**ENV, "STAGING_BANDWIDTH_COMPANY_ID": "1", "STAGING_BANDWIDTH_LINE_ID": "2",
                           "STAGING_BANDWIDTH_TEST_DESTINATION_NUMBER": "+15550001004"})
@patch("checks.public_api_send_roundtrip.get_webhook_payload")
@patch("checks.public_api_send_roundtrip.list_request_ids")
@patch("checks.public_api_send_roundtrip.send_native_message")
@patch("checks.public_api_send_roundtrip.send_message")
def test_run_carriers_writes_one_results_file_for_all_carriers(mock_send, mock_native, mock_ids, mock_get, tmp_path):
    from checks.public_api_send_roundtrip import run_carriers

    mock_send.return_value, mock_native.return_value = "m1", "m2"
    mock_ids.return_value = set()
    mock_get.return_value = ({"data": {"id": "m1"}}, 1)

    with patch.dict("os.environ", {"CANARY_OUT_DIR": str(tmp_path)}):
        text = run_carriers(["twilio", "bandwidth"])

    assert text.splitlines()[0].endswith("PASS")
    assert len(_results(tmp_path)["acs"]) == 4
