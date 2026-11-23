import pytest

import frontend_test.slack_notifier as slack_notifier
from frontend_test.runner import ScenarioResult
from frontend_test.slack_notifier import (
    _color_for_result,
    format_report_links_message,
    format_run_started_message,
    format_scenario_result_message,
    format_single_run_summary,
)


def test_pass_message_shows_checkmark_and_names():
    result = ScenarioResult(set_label="sms_twilio_agent", scenario_name="send_sms_native_twilio", passed=True)

    message = format_scenario_result_message(result)

    assert "✅" in message
    assert "send_sms_native_twilio" in message
    assert "sms_twilio_agent" in message


def test_sms_mms_scenario_gets_the_sms_mms_category_label():
    for name in ["send_sms_native_twilio", "send_mms_native_bandwidth"]:
        result = ScenarioResult(set_label="x", scenario_name=name, passed=True)
        assert "Frontend_Test - sms/mms" in format_scenario_result_message(result)


def test_messages_tab_filters_ui_scenario_gets_its_own_category_label():
    result = ScenarioResult(set_label="messages_tab_filters_agent", scenario_name="messages_tab_filters_ui", passed=True)
    message = format_scenario_result_message(result)
    assert "Frontend_Test - messaging tab category and filters" in message
    assert "Frontend_Test - sms/mms\n" not in message


def test_legos_scenario_gets_its_own_category_label():
    for name in ["send_sms_legos_messages_tab", "send_mms_legos_messages_tab"]:
        result = ScenarioResult(set_label="x", scenario_name=name, passed=False, skipped=True)
        message = format_scenario_result_message(result)
        assert "Frontend_Test - legos - sms/mms" in message
        # Must not also match the plain sms/mms category (a substring of
        # the legos-specific one) -- assert the exact label, not just "in".
        assert "Frontend_Test - sms/mms\n" not in message


def test_group_message_scenario_gets_its_own_category_label():
    result = ScenarioResult(set_label="x", scenario_name="send_group_message_native_twilio", passed=True)
    message = format_scenario_result_message(result)
    assert "Frontend_Test - group message" in message
    # Must not also match the plain sms/mms category (which is a substring
    # of the group-message one's prefix) -- assert the exact label appears.
    assert "Frontend_Test - sms/mms\n" not in message


def test_whatsapp_scenario_gets_the_whatsapp_category_label():
    result = ScenarioResult(set_label="whatsapp_agent", scenario_name="send_whatsapp", passed=True)
    assert "Frontend_Test - whatsapp" in format_scenario_result_message(result)


def test_message_bubble_channel_icon_scenario_gets_its_own_category_label():
    # A pure UI check (no message sent) -- must not fall into the WhatsApp
    # send category just because "whatsapp" is a substring of its name, or
    # a reader triaging Slack would mistake a bubble-icon UI regression for
    # an actual WhatsApp send failure.
    for name in [
        "message_bubble_channel_icon_sms",
        "message_bubble_channel_icon_mms",
        "message_bubble_channel_icon_whatsapp",
    ]:
        result = ScenarioResult(set_label="x", scenario_name=name, passed=True)
        message = format_scenario_result_message(result)
        assert "Frontend_Test - message bubble channel icon" in message
        assert "Frontend_Test - whatsapp" not in message
        assert "Frontend_Test - sms/mms\n" not in message


def test_ui_layout_correctness_scenario_gets_its_own_category_label():
    # Pure geometry check, no message sent -- must not fall into the
    # WhatsApp send category just because "whatsapp" is a substring of the
    # WhatsApp variant's name.
    for name in ["ui_layout_correctness_sms", "ui_layout_correctness_whatsapp"]:
        result = ScenarioResult(set_label="x", scenario_name=name, passed=True)
        message = format_scenario_result_message(result)
        assert "Frontend_Test - ui layout correctness" in message
        assert "Frontend_Test - whatsapp" not in message
        assert "Frontend_Test - sms/mms\n" not in message


def test_inbox_settings_category_visibility_scenario_gets_its_own_category_label():
    # Pure UI check, no message sent -- must not fall into the WhatsApp
    # send category just because "whatsapp" is a substring of the name.
    for name in [
        "inbox_settings_category_visibility_sms",
        "inbox_settings_category_visibility_whatsapp",
    ]:
        result = ScenarioResult(set_label="x", scenario_name=name, passed=True)
        message = format_scenario_result_message(result)
        assert "Frontend_Test - inbox settings category visibility" in message
        assert "Frontend_Test - whatsapp" not in message
        assert "Frontend_Test - sms/mms\n" not in message


def test_sms_template_crud_scenario_gets_its_own_category_label():
    result = ScenarioResult(set_label="x", scenario_name="sms_template_crud", passed=True)
    message = format_scenario_result_message(result)
    assert "Frontend_Test - sms template crud" in message
    assert "Frontend_Test - sms/mms\n" not in message


def test_whatsapp_template_conditional_enablement_scenario_gets_its_own_category_label():
    # Pure UI check (service-window locked/free-text state + select+send an
    # approved template) -- must not fall into the generic WhatsApp send
    # category just because "whatsapp" is a substring of its name.
    for name in [
        "whatsapp_template_conditional_enablement_locked",
        "whatsapp_template_conditional_enablement_free_text",
    ]:
        result = ScenarioResult(set_label="x", scenario_name=name, passed=True)
        message = format_scenario_result_message(result)
        assert "Frontend_Test - whatsapp template conditional enablement" in message
        # "Frontend_Test - whatsapp template conditional
        # enablement" contains "Frontend_Test - whatsapp" as a
        # literal prefix substring -- assert the exact generic category
        # (with its line break) is absent, not just that substring.
        assert "Frontend_Test - whatsapp\n" not in message


def test_group_creation_reduced_view_scenario_gets_its_own_category_label():
    # Pure UI/viewport regression check -- must not fall into the generic
    # "group message" category (which is a substring-prefix match risk
    # since both names contain "group"), since no message is sent here.
    for name in ["group_creation_reduced_view", "group_creation_breakpoint_staleness"]:
        result = ScenarioResult(set_label="x", scenario_name=name, passed=True)
        message = format_scenario_result_message(result)
        assert "Frontend_Test - group creation reduced view" in message
        assert "Frontend_Test - group message\n" not in message


def test_whatsapp_audio_caption_split_failure_scenario_gets_its_own_category_label():
    # MES-3535 regression -- must not fall into the generic "whatsapp"
    # category (substring-match risk, since this name contains "whatsapp").
    result = ScenarioResult(set_label="x", scenario_name="whatsapp_audio_caption_split_failure", passed=True)
    message = format_scenario_result_message(result)
    assert "Frontend_Test - whatsapp audio caption split" in message
    assert "Frontend_Test - whatsapp\n" not in message


def test_whatsapp_username_only_contact_scenario_gets_its_own_category_label():
    # Pure UI/validation check (header + info popover + disabled Send),
    # no message actually sent -- must not fall into the generic
    # WhatsApp send category just because "whatsapp" is a substring.
    result = ScenarioResult(set_label="x", scenario_name="whatsapp_username_only_contact", passed=True)
    message = format_scenario_result_message(result)
    assert "Frontend_Test - whatsapp username only contact" in message
    # "Frontend_Test - whatsapp username only contact"
    # contains "Frontend_Test - whatsapp" as a literal prefix
    # substring -- assert the exact generic category (with its line
    # break) is absent, not just that substring.
    assert "Frontend_Test - whatsapp\n" not in message


def test_error_case_scenario_gets_the_error_category_label():
    result = ScenarioResult(set_label="x", scenario_name="mms_invalid_attachment_error", passed=True)
    assert "Frontend_Test - error msg" in format_scenario_result_message(result)


def test_whatsapp_error_case_scenario_gets_the_error_category_not_whatsapp():
    # Carrier/backend-level error cases whose name happens to contain
    # "whatsapp" (e.g. a bad-destination-number or content-policy case)
    # must still be checked before the generic "whatsapp" send category,
    # same substring-ordering bug already fixed for other categories.
    for name in [
        "send_whatsapp_invalid_destination_error",
        "send_whatsapp_content_policy_error",
    ]:
        result = ScenarioResult(set_label="x", scenario_name=name, passed=True)
        message = format_scenario_result_message(result)
        assert "Frontend_Test - error msg" in message
        assert "Frontend_Test - whatsapp" not in message


def test_passed_error_case_message_says_correctly_rejected_not_just_passed():
    result = ScenarioResult(set_label="x", scenario_name="mms_invalid_attachment_error", passed=True)
    message = format_scenario_result_message(result)
    assert "correctly rejected" in message
    assert "nothing was sent" in message


def test_failed_error_case_message_says_expected_rejection_did_not_happen():
    result = ScenarioResult(
        set_label="x", scenario_name="mms_invalid_attachment_error", passed=False, error="boom"
    )
    message = format_scenario_result_message(result)
    assert "expected rejection did not happen" in message.lower()


def test_normal_pass_fail_messages_unaffected_by_error_case_wording():
    passed = ScenarioResult(set_label="x", scenario_name="send_sms_native_twilio", passed=True)
    failed = ScenarioResult(set_label="x", scenario_name="send_sms_native_twilio", passed=False, error="boom")
    assert "correctly rejected" not in format_scenario_result_message(passed)
    assert "expected rejection" not in format_scenario_result_message(failed).lower()


def test_color_is_good_for_pass_and_danger_for_fail():
    assert _color_for_result(True) == "good"
    assert _color_for_result(False) == "danger"


def test_suite_summary_counts_pass_and_fail():
    from frontend_test.slack_notifier import format_suite_summary_message

    results = [
        ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=True),
        ScenarioResult(set_label="b", scenario_name="send_mms_native_bandwidth", passed=False, error="boom"),
    ]

    message = format_suite_summary_message(results)

    assert "1/2" in message
    assert "Frontend_Test - sms/mms" in message


def test_suite_summary_color_is_danger_if_any_failed():
    from frontend_test.slack_notifier import _color_for_suite

    all_passed = [ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=True)]
    one_failed = [
        ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=True),
        ScenarioResult(set_label="b", scenario_name="send_mms_native_bandwidth", passed=False),
    ]

    assert _color_for_suite(all_passed) == "good"
    assert _color_for_suite(one_failed) == "danger"


def test_results_are_grouped_by_category_not_lumped_under_the_first_ones():
    from frontend_test.slack_notifier import _group_results_by_category

    results = [
        ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=True),
        ScenarioResult(set_label="b", scenario_name="send_whatsapp", passed=False),
        ScenarioResult(set_label="c", scenario_name="mms_invalid_attachment_error", passed=True),
        ScenarioResult(set_label="d", scenario_name="send_mms_native_bandwidth", passed=True),
        ScenarioResult(set_label="e", scenario_name="send_group_message_native_twilio", passed=True),
    ]

    grouped = _group_results_by_category(results)

    assert set(grouped.keys()) == {
        "Frontend_Test - sms/mms",
        "Frontend_Test - whatsapp",
        "Frontend_Test - error msg",
        "Frontend_Test - group message",
    }
    assert len(grouped["Frontend_Test - sms/mms"]) == 2
    assert len(grouped["Frontend_Test - whatsapp"]) == 1
    assert len(grouped["Frontend_Test - error msg"]) == 1
    assert len(grouped["Frontend_Test - group message"]) == 1


def test_fail_message_shows_cross_and_error():
    result = ScenarioResult(
        set_label="mms_bandwidth_agent",
        scenario_name="send_mms_native_bandwidth",
        passed=False,
        error="Locator expected to be visible\nActual value: None",
    )

    message = format_scenario_result_message(result)

    assert "❌" in message
    assert "send_mms_native_bandwidth" in message
    assert "Locator expected to be visible" in message


def test_fail_message_truncates_long_errors():
    long_error = "x" * 5000
    result = ScenarioResult(
        set_label="group_message_twilio_agent",
        scenario_name="send_group_message_native_twilio",
        passed=False,
        error=long_error,
    )

    message = format_scenario_result_message(result)

    assert len(message) < 2500  # Slack blocks/messages have practical size limits


def test_skipped_message_shows_skip_icon_and_reason():
    result = ScenarioResult(
        set_label="skipped",
        scenario_name="test_send_sms_legos_messages_tab",
        passed=False,
        skipped=True,
        error="send_sms_legos has no target data in targets.py yet",
    )

    message = format_scenario_result_message(result)

    assert "⏭️" in message
    assert "test_send_sms_legos_messages_tab" in message
    assert "no target data" in message
    # A skip must never read as a pass or a fail.
    assert "✅" not in message
    assert "❌" not in message


def test_color_is_warning_for_skipped():
    assert _color_for_result(False, skipped=True) == "warning"
    assert _color_for_result(True, skipped=True) == "warning"  # skip always wins over passed


def test_suite_summary_shows_skip_count():
    from frontend_test.slack_notifier import format_suite_summary_message

    results = [
        ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=True),
        ScenarioResult(set_label="b", scenario_name="send_sms_legos_messages_tab", passed=False, skipped=True),
    ]

    message = format_suite_summary_message(results)

    assert "1/2" in message
    assert "1 skipped" in message


def test_suite_color_is_warning_when_only_skips_no_failures():
    from frontend_test.slack_notifier import _color_for_suite

    results = [
        ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=True),
        ScenarioResult(set_label="b", scenario_name="send_sms_legos_messages_tab", passed=False, skipped=True),
    ]

    assert _color_for_suite(results) == "warning"


def test_suite_color_is_still_danger_if_a_real_failure_exists_alongside_a_skip():
    from frontend_test.slack_notifier import _color_for_suite

    results = [
        ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=False, error="boom"),
        ScenarioResult(set_label="b", scenario_name="send_sms_legos_messages_tab", passed=False, skipped=True),
    ]

    assert _color_for_suite(results) == "danger"


def test_single_run_summary_shows_overall_counts_once_not_per_scenario():
    # The whole point of this format vs. send_suite_results' one-thread-
    # per-category shape: ONE overall count line, not a repeated per-
    # category "N/M scenarios passed" summary for every category.
    results = [
        ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=True),
        ScenarioResult(set_label="b", scenario_name="send_mms_native_bandwidth", passed=False, error="boom"),
        ScenarioResult(set_label="c", scenario_name="send_whatsapp", passed=False, skipped=True),
    ]

    message = format_single_run_summary(results)

    assert "1/3 passed" in message
    assert "1 failed" in message
    assert "1 skipped" in message


def test_single_run_summary_has_one_line_per_category_breakdown():
    results = [
        ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=True),
        ScenarioResult(set_label="b", scenario_name="send_mms_native_bandwidth", passed=True),
        ScenarioResult(set_label="c", scenario_name="send_whatsapp", passed=True),
    ]

    message = format_single_run_summary(results)

    assert "Frontend_Test - sms/mms: 2/2 passed" in message
    assert "Frontend_Test - whatsapp: 1/1 passed" in message


def test_single_run_summary_category_breakdown_shows_failed_count_too():
    results = [
        ScenarioResult(set_label="a", scenario_name="send_whatsapp", passed=False, error="boom"),
    ]

    message = format_single_run_summary(results)

    assert "Frontend_Test - whatsapp: 0/1 passed, 1 failed" in message


def test_single_run_summary_category_line_gets_a_green_check_when_all_passed():
    results = [
        ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=True),
    ]

    message = format_single_run_summary(results)

    assert "✅ Frontend_Test - sms/mms: 1/1 passed" in message


def test_single_run_summary_category_line_gets_a_red_x_when_it_has_a_failure():
    results = [
        ScenarioResult(set_label="a", scenario_name="send_whatsapp", passed=False, error="boom"),
    ]

    message = format_single_run_summary(results)

    assert "❌ Frontend_Test - whatsapp: 0/1 passed, 1 failed" in message


def test_single_run_summary_category_line_gets_a_warning_when_only_skipped_no_failures():
    results = [
        ScenarioResult(set_label="a", scenario_name="send_whatsapp", passed=False, skipped=True),
    ]

    message = format_single_run_summary(results)

    assert "⚠️ Frontend_Test - whatsapp: 0/1 passed, 1 skipped" in message
    assert "❌" not in message


def test_single_run_summary_shows_a_score_so_a_dev_knows_whether_to_open_the_report():
    # Per user feedback (2026-09-22): "as a dev I will know if he need to
    # look in report or not" -- the score must be visible in the Slack
    # message itself, not require opening the attachment first.
    results = [
        ScenarioResult(set_label="a", scenario_name="x", passed=True),
        ScenarioResult(set_label="b", scenario_name="y", passed=False, error="boom"),
    ]

    message = format_single_run_summary(results)

    assert "50%" in message


def test_single_run_summary_no_longer_embeds_the_report_links_itself():
    # Per user feedback (2026-09-24): the links were buried at the bottom
    # of the (often long, "Show more"-collapsed) summary body -- moved to
    # their own first threaded reply instead (format_report_links_message,
    # posted by send_single_run_summary). The summary body itself no
    # longer carries link/attachment wording.
    results = [ScenarioResult(set_label="a", scenario_name="x", passed=True)]

    message = format_single_run_summary(results)

    assert "report" not in message.lower()
    assert "overview" not in message.lower()
    assert "attached below" not in message.lower()


def test_single_run_summary_never_includes_individual_scenario_names():
    # Per-scenario detail belongs in the attached HTML report, not the
    # Slack message itself -- that's the whole noise-reduction point.
    results = [
        ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=True),
    ]

    message = format_single_run_summary(results)

    assert "send_sms_native_twilio" not in message


def test_report_links_message_uses_links_when_urls_are_provided_instead_of_attached_wording():
    message = format_report_links_message(
        report_url="https://ci.example.com/qa/Frontend_Test/20260923T140000Z/report.html",
        overview_url="https://ci.example.com/qa/Frontend_Test/overview.html",
    )

    assert "https://ci.example.com/qa/Frontend_Test/20260923T140000Z/report.html" in message
    assert "https://ci.example.com/qa/Frontend_Test/overview.html" in message
    assert "View report" in message
    assert "View overview" in message
    assert "attached below" not in message


def test_report_links_message_falls_back_to_attached_wording_without_urls():
    message = format_report_links_message(report_url=None, overview_url=None)

    assert "attached below" in message


def test_run_started_message_shows_the_live_test_count():
    message = format_run_started_message(7)

    assert "7" in message
    assert "started" in message.lower()


def test_run_started_message_singular_test_wording():
    message = format_run_started_message(1)

    assert "1 live test" in message
    assert "1 live tests" not in message


def test_run_started_message_says_test_not_scenario():
    """A single pytest _live item can run a ScenarioSet with more than one
    scenario in it (e.g. test_group_creation_reduced_view_live.py runs 2) --
    conftest.py's pytest_collection_modifyitems counts pytest items, not
    scenarios, so the message must say what's actually being counted."""
    message = format_run_started_message(3)

    assert "scenario" not in message.lower()


class _FakeSlackResponse:
    def __init__(self, ts):
        self._ts = ts

    def raise_for_status(self):
        pass

    def json(self):
        return {"ok": True, "ts": self._ts}


def test_send_single_run_summary_posts_links_as_the_first_threaded_reply(monkeypatch):
    # Per user feedback (2026-09-24): View report / View overview were
    # buried at the bottom of the summary body, easy to miss behind
    # Slack's "Show more" collapse on a long category breakdown. Post them
    # as their own first reply in the thread instead, before any
    # screenshot/video/report-file uploads.
    posted = []

    def fake_post(url, headers=None, json=None, timeout=None):
        posted.append(json)
        return _FakeSlackResponse(ts=f"ts-{len(posted)}")

    monkeypatch.setattr(slack_notifier.requests, "post", fake_post)

    results = [ScenarioResult(set_label="a", scenario_name="x", passed=True)]
    slack_notifier.send_single_run_summary(
        results,
        report_url="https://ci.example.com/qa/Frontend_Test/20260924T190000Z/report.html",
        overview_url="https://ci.example.com/qa/Frontend_Test/overview.html",
        token="xoxb-fake",
        channel="C123",
    )

    assert len(posted) == 2
    summary_call, links_call = posted
    summary_text = summary_call["attachments"][0]["text"]
    links_text = links_call["attachments"][0]["text"]

    assert "View report" not in summary_text
    assert "View overview" not in summary_text
    assert "View report" in links_text
    assert "View overview" in links_text
    assert "thread_ts" not in summary_call
    assert links_call["thread_ts"] == "ts-1"


def test_send_single_run_summary_skips_video_upload_when_the_report_link_is_available(monkeypatch, tmp_path):
    # Per user feedback (2026-09-24): once report_url is set, the video is
    # already reachable from the report itself (record_run copies it into
    # the run's own history/ folder, which the `pages` job publishes
    # alongside report.html) -- no need to also post it to Slack.
    monkeypatch.setattr(slack_notifier.requests, "post", lambda *a, **k: _FakeSlackResponse(ts="ts-1"))
    uploaded = []
    monkeypatch.setattr(slack_notifier, "_upload_file", lambda *a, **k: uploaded.append(a))

    video = tmp_path / "set.webm"
    video.write_bytes(b"fakewebmdata")
    results = [
        ScenarioResult(set_label="a", scenario_name="x", passed=True, video_path=str(video)),
    ]

    slack_notifier.send_single_run_summary(
        results,
        report_url="https://ci.example.com/qa/Frontend_Test/20260924T190000Z/report.html",
        overview_url="https://ci.example.com/qa/Frontend_Test/overview.html",
        token="xoxb-fake",
        channel="C123",
    )

    assert uploaded == []


def test_send_single_run_summary_still_uploads_files_when_the_links_reply_fails(monkeypatch, tmp_path):
    # Matches the same pattern already established (and Qodo-reviewed) in
    # _send_one_category_thread/send_suite_results: isolate each post/
    # upload so one failure can't skip the rest, then raise ONE aggregated
    # error only after everything deliverable has actually been attempted.
    # Confirmed real (2026-09-25, Qodo review finding on this MR): before
    # this fix, a links-reply failure propagated straight out of
    # send_single_run_summary, and the report/overview fallback files and
    # every video were never even attempted.
    call_count = {"n": 0}

    def fake_post(url, headers=None, json=None, timeout=None):
        call_count["n"] += 1
        if call_count["n"] == 2:  # the links reply, posted second
            raise RuntimeError("Slack is down")
        return _FakeSlackResponse(ts=f"ts-{call_count['n']}")

    monkeypatch.setattr(slack_notifier.requests, "post", fake_post)
    uploaded = []
    monkeypatch.setattr(slack_notifier, "_upload_file", lambda *a, **k: uploaded.append(a))

    report_path = tmp_path / "report.html"
    report_path.write_text("<html></html>")
    results = [ScenarioResult(set_label="a", scenario_name="x", passed=True)]

    with pytest.raises(RuntimeError, match="Slack is down"):
        slack_notifier.send_single_run_summary(
            results,
            report_path=str(report_path),
            token="xoxb-fake",
            channel="C123",
        )

    assert len(uploaded) == 1  # the report file fallback still got attempted


def test_send_single_run_summary_still_uploads_video_without_a_report_link(monkeypatch, tmp_path):
    # Fallback preserved for the no-Pages-configured case -- there's no
    # other way to reach the video without CANARY_OVERVIEW_BASE_URL set.
    monkeypatch.setattr(slack_notifier.requests, "post", lambda *a, **k: _FakeSlackResponse(ts="ts-1"))
    uploaded = []
    monkeypatch.setattr(slack_notifier, "_upload_file", lambda *a, **k: uploaded.append(a))

    video = tmp_path / "set.webm"
    video.write_bytes(b"fakewebmdata")
    results = [
        ScenarioResult(set_label="a", scenario_name="x", passed=True, video_path=str(video)),
    ]

    slack_notifier.send_single_run_summary(results, token="xoxb-fake", channel="C123")

    assert len(uploaded) == 1


def test_overview_whatsapp_template_crud_is_not_filed_as_an_sms_template_check():
    from frontend_test.categorization import category_label
    assert category_label("whatsapp_template_crud") == "Frontend_Test - overview whatsapp template crud"
    assert category_label("sms_template_crud") == "Frontend_Test - sms template crud"


def test_aima_connect_number_scenarios_get_their_own_category():
    from frontend_test.categorization import category_label
    for name in ("aima_connect_number_draft", "aima_connect_number_validation", "aima_connect_number_publish"):
        assert category_label(name) == "Frontend_Test - overview aima connect number"
