import os

from frontend_test.html_report import _unique_videos, generate_html_report, video_display_name, write_html_report
from frontend_test.runner import ScenarioResult


def test_report_shows_overall_pass_fail_skip_counts():
    results = [
        ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=True),
        ScenarioResult(set_label="b", scenario_name="send_mms_native_bandwidth", passed=False, error="boom"),
        ScenarioResult(set_label="c", scenario_name="send_sms_legos_messages_tab", passed=False, skipped=True),
    ]
    html = generate_html_report(results)
    # Boxed KPI tiles, matching the reference test-management UI's header
    # (PASSED/FAILED/SKIPPED boxes with a big count each).
    assert '<span class="tile-count tile-count-good">1</span><span class="tile-label">PASSED</span>' in html
    assert '<span class="tile-count tile-count-danger">1</span><span class="tile-label">FAILED</span>' in html
    assert '<span class="tile-count tile-count-skipped">1</span><span class="tile-label">SKIPPED</span>' in html
    assert "stat-label-danger" in html
    assert "stat-label-skipped" in html


def test_report_shows_summary_tiles_for_passed_failed_skipped_and_score():
    results = [
        ScenarioResult(set_label="a", scenario_name="x", passed=True),
        ScenarioResult(set_label="b", scenario_name="y", passed=True),
        ScenarioResult(set_label="c", scenario_name="z", passed=False, error="boom"),
        ScenarioResult(set_label="d", scenario_name="w", passed=False, skipped=True),
    ]
    html = generate_html_report(results)
    assert 'class="summary-tile' in html
    assert "STABILITY SCORE" in html
    assert "50%" in html  # 2/4 -> score


def test_report_has_one_accordion_row_per_scenario():
    results = [
        ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=True),
        ScenarioResult(set_label="b", scenario_name="send_whatsapp", passed=True),
        ScenarioResult(set_label="c", scenario_name="send_mms_native_bandwidth", passed=False, error="boom"),
    ]
    html = generate_html_report(results)
    assert html.count('class="accordion-row') == 3
    assert 'data-index="0"' in html
    assert 'data-index="1"' in html
    assert 'data-index="2"' in html


def test_report_has_one_filter_chip_per_category_plus_an_all_chip():
    results = [
        ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=True),
        ScenarioResult(set_label="b", scenario_name="send_whatsapp", passed=True),
    ]
    html = generate_html_report(results)
    assert 'data-filter="all"' in html
    assert 'data-filter="Frontend_Test-sms-mms"' in html
    assert 'data-filter="Frontend_Test-whatsapp"' in html


def test_report_filter_chip_shows_pass_count():
    results = [
        ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=True),
        ScenarioResult(set_label="b", scenario_name="send_mms_native_twilio", passed=True),
    ]
    html = generate_html_report(results)
    assert "2/2" in html


def test_report_filter_chip_color_is_danger_when_category_has_a_failure():
    results = [
        ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=False, error="boom"),
    ]
    html = generate_html_report(results)
    assert "#ef4444" in html  # the danger color hex used for the filter chip


def test_report_failed_and_skipped_status_badges_use_high_contrast_text():
    html = generate_html_report(
        [
            ScenarioResult(set_label="a", scenario_name="x", passed=False, error="boom"),
            ScenarioResult(set_label="a", scenario_name="y", passed=False, skipped=True),
        ]
    )
    assert "--status-danger: #ffffff" in html
    assert "--status-skipped: #1c1917" in html
    assert "--status-danger-bg: #ef4444" in html
    assert "--status-skipped-bg: #eab308" in html
    assert ">Failed<" in html
    assert ">Skipped<" in html
    assert 'class="count-pill count-failed">1 failed</span>' in html
    assert 'class="count-pill count-skipped">1 skipped</span>' in html
    assert "tile-count-danger" in html
    assert "tile-count-skipped" in html


def test_report_filter_chip_color_is_good_when_category_all_passed():
    results = [
        ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=True),
    ]
    html = generate_html_report(results)
    assert "#22c55e" in html  # the good color hex


def test_report_includes_a_category_description():
    results = [
        ScenarioResult(set_label="a", scenario_name="send_whatsapp", passed=True),
    ]
    html = generate_html_report(results)
    assert "Real WhatsApp sends" in html


def test_report_expands_the_first_failed_scenario_by_default():
    # Mirrors the reference test-management UI: opening a run's report
    # should land on a failure already expanded to investigate, not an
    # arbitrary passing row -- a dev shouldn't have to hunt for what broke.
    results = [
        ScenarioResult(set_label="a", scenario_name="passes_first", passed=True),
        ScenarioResult(set_label="b", scenario_name="fails_second", passed=False, error="boom"),
        ScenarioResult(set_label="c", scenario_name="passes_third", passed=True),
    ]
    html = generate_html_report(results)
    assert 'class="accordion-row expanded" data-index="1"' in html
    assert 'class="accordion-content expanded" id="content-1"' in html


def test_report_expands_the_first_scenario_when_nothing_failed():
    results = [
        ScenarioResult(set_label="a", scenario_name="passes_first", passed=True),
        ScenarioResult(set_label="b", scenario_name="passes_second", passed=True),
    ]
    html = generate_html_report(results)
    assert 'class="accordion-row expanded" data-index="0"' in html
    assert 'class="accordion-content expanded" id="content-0"' in html


def test_report_shows_status_filter_chips_with_counts():
    results = [
        ScenarioResult(set_label="a", scenario_name="x", passed=True),
        ScenarioResult(set_label="b", scenario_name="y", passed=False, error="boom"),
        ScenarioResult(set_label="c", scenario_name="z", passed=False, skipped=True),
    ]
    html = generate_html_report(results)
    assert 'data-status-filter="all"' in html
    assert 'data-status-filter="passed"' in html
    assert 'data-status-filter="failed"' in html
    assert 'data-status-filter="skipped"' in html
    assert "#eab308" in html  # skipped yellow


def test_report_includes_a_search_input():
    html = generate_html_report([ScenarioResult(set_label="a", scenario_name="x", passed=True)])
    assert 'id="scenario-search"' in html
    assert "filterScenarios()" in html


def test_report_shows_console_errors_in_diagnostics_block():
    results = [
        ScenarioResult(
            set_label="a",
            scenario_name="x",
            passed=False,
            error="boom",
            console_errors=["TypeError: Cannot read properties of undefined"],
        ),
    ]
    html = generate_html_report(results)
    assert "BROWSER CONSOLE" in html
    assert "TypeError: Cannot read properties of undefined" in html


def test_report_shows_network_errors_in_diagnostics_block():
    results = [
        ScenarioResult(
            set_label="a",
            scenario_name="x",
            passed=False,
            error="boom",
            network_errors=["POST https://example.com/send -> 503"],
        ),
    ]
    html = generate_html_report(results)
    assert "NETWORK" in html
    assert "<th>Duration</th>" in html
    assert "POST" in html
    assert "https://example.com/send" in html
    assert "503" in html


def test_console_and_network_cards_show_empty_state_when_nothing_captured():
    """Per user request (2026-09-23): Console/Network are always-present
    cards now, matching Screenshot/Video's pattern -- so an empty state
    ("No X captured") is expected and correct here, not something to
    omit. What must still be absent is the actual heading text used as
    the lightbox title, since there's no template to open."""
    results = [ScenarioResult(set_label="a", scenario_name="x", passed=False, error="boom")]
    html = generate_html_report(results)
    assert "BROWSER CONSOLE" not in html
    assert "No console errors captured." in html
    assert "No network failures captured." in html


def test_report_shows_scenario_duration():
    results = [ScenarioResult(set_label="a", scenario_name="x", passed=True, duration_ms=12430)]
    html = generate_html_report(results)
    assert "12.43s" in html


def test_report_omits_duration_when_not_recorded():
    results = [ScenarioResult(set_label="a", scenario_name="x", passed=False, error="boom")]
    html = generate_html_report(results)  # must not raise on a missing duration
    assert "Nones" not in html


def test_report_exposes_trace_download_link_when_trace_path_present(tmp_path):
    trace = tmp_path / "x-trace.zip"
    trace.write_bytes(b"faketracezipdata")
    results = [
        ScenarioResult(set_label="a", scenario_name="x", passed=False, error="boom", trace_path=str(trace))
    ]
    html = generate_html_report(results)
    assert "Trace" in html


def test_trace_card_shows_the_info_popover_explaining_what_it_contains():
    """Per user request (2026-09-23): explain what a trace actually
    contains (action timeline, DOM snapshots, network, console, etc.)
    directly on the Trace artifact card, not just in a plain-text hover
    tooltip -- a well-structured popover, always present regardless of
    whether this particular scenario has a captured trace."""
    passed = [ScenarioResult(set_label="a", scenario_name="x", passed=True)]
    failed = [ScenarioResult(set_label="a", scenario_name="x", passed=False, error="boom")]
    for results in (passed, failed):
        html = generate_html_report(results)
        assert "info-popover" in html
        assert "Action timeline" in html
        assert "Network requests, responses" in html


def test_report_omits_trace_link_when_no_trace_path():
    results = [ScenarioResult(set_label="a", scenario_name="x", passed=True)]
    html = generate_html_report(results)
    assert "&#128269; Trace" not in html
    assert "No trace captured." in html


def test_report_shows_run_number_and_duration_when_provided():
    html = generate_html_report(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        run_number=1842,
        run_duration_seconds=134,
    )
    assert "Run #1842" in html
    assert "Duration: 2m 14s" in html


def test_report_zero_pads_a_small_run_number():
    html = generate_html_report(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        run_number=1,
    )
    assert "Run #001" in html


def test_report_title_is_title_case():
    html = generate_html_report([ScenarioResult(set_label="a", scenario_name="x", passed=True)])
    assert "Frontend-Messaging-Canary &mdash; Run Report" in html


def test_report_shows_artifacts_heading_with_trace_and_logs_buttons(tmp_path):
    trace = tmp_path / "x-trace.zip"
    trace.write_bytes(b"faketracezipdata")
    results = [
        ScenarioResult(
            set_label="a",
            scenario_name="x",
            passed=False,
            error="boom",
            trace_path=str(trace),
            timestamp="2026-09-22T17:55:00+00:00",
            console_errors=["some error"],
        )
    ]
    html = generate_html_report(results)
    assert "ARTIFACTS" in html
    assert "&#128269; Trace" in html
    assert "View Datadog logs" in html


def test_report_shows_execution_steps_without_step_timings():
    html = generate_html_report(
        [ScenarioResult(set_label="a", scenario_name="send_whatsapp", passed=False, error="boom")]
    )
    assert "EXECUTION STEPS" in html
    assert "Send message" in html
    assert "Login" in html
    assert "1.2s" not in html
    assert "8.9s" not in html


def test_report_shows_screenshot_and_video_artifacts_on_a_passing_scenario(tmp_path):
    screenshot = tmp_path / "shot.png"
    screenshot.write_bytes(b"\x89PNG\r\n\x1a\nfakepngdata")
    video = tmp_path / "set.webm"
    video.write_bytes(b"fakewebmdata")
    html = generate_html_report(
        [
            ScenarioResult(
                set_label="shared_set",
                scenario_name="send_sms_native_twilio",
                passed=True,
                screenshot_path=str(screenshot),
                video_path=str(video),
            )
        ]
    )
    assert "ARTIFACTS" in html
    assert "Screenshot" in html
    assert "Video" in html
    assert "data:image/png;base64," in html
    assert "shared_set-recording.webm" in html
    assert html.index("artifact-row-media") < html.index("artifact-row-diagnostics")
    assert html.index("Screenshot") < html.index("Video") < html.index("Trace") < html.index(">Logs<")
    assert html.index("Assertion") < html.index(">Console<") < html.index(">Network<")
    assert html.index(">Logs<") < html.index("Assertion")


def test_report_shows_download_report_link_when_given():
    html = generate_html_report(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        download_link="download.zip",
    )
    assert 'href="download.zip"' in html
    assert "Download report" in html


def test_report_omits_download_report_link_when_not_given():
    html = generate_html_report([ScenarioResult(set_label="a", scenario_name="x", passed=True)])
    assert "Download report" not in html


def test_report_omits_logs_button_when_no_diagnostics_captured():
    results = [ScenarioResult(set_label="a", scenario_name="x", passed=False, error="boom")]
    html = generate_html_report(results)
    assert "&#128196; Logs" not in html


def test_report_omits_run_number_and_duration_when_not_provided():
    html = generate_html_report([ScenarioResult(set_label="a", scenario_name="x", passed=True)])
    assert "#None" not in html


def test_report_shows_network_duration_column_when_timing_was_captured():
    results = [
        ScenarioResult(
            set_label="a",
            scenario_name="x",
            passed=False,
            error="boom",
            network_errors=["POST https://example.com/send -> 503 (142ms)"],
        ),
    ]
    html = generate_html_report(results)
    assert "142ms" in html
    assert "<th>Duration</th>" in html


def test_report_shows_expected_and_received_when_the_runner_split_them():
    results = [
        ScenarioResult(
            set_label="a",
            scenario_name="x",
            passed=False,
            error="Expected: visible\nReceived: hidden",
            expected="visible",
            received="hidden",
        ),
    ]
    html = generate_html_report(results)
    assert "Expected" in html
    assert "visible" in html
    assert "Received" in html
    assert "hidden" in html


def test_report_includes_error_text_for_failed_scenario():
    results = [
        ScenarioResult(
            set_label="a",
            scenario_name="send_mms_native_bandwidth",
            passed=False,
            error="Locator expected to be visible\nActual value: None",
        )
    ]
    html = generate_html_report(results)
    assert "Locator expected to be visible" in html


def test_report_escapes_html_in_error_text():
    results = [
        ScenarioResult(
            set_label="a",
            scenario_name="send_mms_native_bandwidth",
            passed=False,
            error="<script>alert('x')</script>",
        )
    ]
    html = generate_html_report(results)
    assert "<script>alert" not in html
    assert "&lt;script&gt;" in html


def test_report_embeds_screenshot_as_clickable_thumbnail(tmp_path):
    screenshot = tmp_path / "shot.png"
    screenshot.write_bytes(b"\x89PNG\r\n\x1a\nfakepngdata")
    results = [
        ScenarioResult(
            set_label="a",
            scenario_name="send_sms_native_twilio",
            passed=True,
            screenshot_path=str(screenshot),
        )
    ]
    html = generate_html_report(results)
    assert "data:image/png;base64," in html
    assert "openLightboxImage" in html


def test_report_skips_screenshot_silently_when_file_missing():
    results = [
        ScenarioResult(
            set_label="a",
            scenario_name="send_sms_native_twilio",
            passed=True,
            screenshot_path="/nonexistent/path.png",
        )
    ]
    html = generate_html_report(results)  # must not raise
    assert "data:image/png;base64," not in html


def test_report_never_embeds_video_links_to_relative_filename_instead(tmp_path):
    # Per user decision (2026-09-22, option 2): screenshots stay embedded,
    # but video does NOT -- even deduplicated once per set, a real full
    # run's total video embed size came out to 100-300MB+. The thumbnail
    # instead links to the SAME filename slack_notifier.send_single_run_summary
    # uploads that recording as, under this run's Slack thread.
    video = tmp_path / "set.webm"
    video.write_bytes(b"fakewebmdata")
    results = [
        ScenarioResult(
            set_label="shared_set", scenario_name="send_sms_native_twilio", passed=True, video_path=str(video)
        ),
    ]
    html = generate_html_report(results)
    assert "base64" not in html
    assert "shared_set-recording.webm" in html
    assert "openLightboxVideo" in html


def test_report_references_each_unique_video_exactly_once(tmp_path):
    video = tmp_path / "set.webm"
    video.write_bytes(b"fakewebmdata")
    results = [
        ScenarioResult(
            set_label="shared_set", scenario_name="send_sms_native_twilio", passed=True, video_path=str(video)
        ),
        ScenarioResult(
            set_label="shared_set", scenario_name="send_mms_native_twilio", passed=True, video_path=str(video)
        ),
    ]
    html = generate_html_report(results)
    # Appears twice per scenario detail panel (onclick + title tooltip) x 2
    # scenarios sharing this video -- the point is it's the SAME filename
    # every time, not a fresh embed per scenario.
    assert html.count("shared_set-recording.webm") == 4


def test_unique_videos_deduplicates_by_path_keeping_set_label():
    results = [
        ScenarioResult(set_label="a", scenario_name="x", passed=True, video_path="/tmp/shared.webm"),
        ScenarioResult(set_label="a", scenario_name="y", passed=True, video_path="/tmp/shared.webm"),
        ScenarioResult(set_label="b", scenario_name="z", passed=True, video_path="/tmp/other.webm"),
        ScenarioResult(set_label="c", scenario_name="w", passed=True),
    ]
    assert _unique_videos(results) == [("/tmp/shared.webm", "a"), ("/tmp/other.webm", "b")]


def test_video_display_name_matches_slack_upload_convention():
    assert video_display_name("shared_set", "/tmp/page@abc123.webm") == "shared_set-recording.webm"


def test_report_shows_a_computed_pass_rate_score():
    results = [
        ScenarioResult(set_label="a", scenario_name="x", passed=True),
        ScenarioResult(set_label="b", scenario_name="y", passed=False, error="boom"),
        ScenarioResult(set_label="c", scenario_name="z", passed=False, skipped=True),
    ]
    html = generate_html_report(results)
    # 1/3 -> 33%, scored across all statuses (skipped counts against the score)
    assert "33%" in html


def test_report_score_is_100_when_everything_passes():
    results = [ScenarioResult(set_label="a", scenario_name="x", passed=True)]
    html = generate_html_report(results)
    assert "100%" in html


def test_report_shows_missing_evidence_placeholder_for_failed_scenario_without_screenshot_or_video():
    results = [
        ScenarioResult(set_label="a", scenario_name="onboarding_never_cleared", passed=False, error="boom"),
    ]
    html = generate_html_report(results)
    assert "No screenshot or recording captured" in html


def test_report_omits_missing_evidence_placeholder_when_screenshot_present(tmp_path):
    screenshot = tmp_path / "shot.png"
    screenshot.write_bytes(b"\x89PNG\r\n\x1a\nfakepngdata")
    results = [
        ScenarioResult(
            set_label="a", scenario_name="x", passed=False, error="boom", screenshot_path=str(screenshot)
        ),
    ]
    html = generate_html_report(results)
    assert "No screenshot or recording captured" not in html


def test_report_omits_missing_evidence_placeholder_for_passing_scenario():
    results = [ScenarioResult(set_label="a", scenario_name="x", passed=True)]
    html = generate_html_report(results)
    assert "No screenshot or recording captured" not in html


def test_report_formats_generated_at_as_24h_without_seconds_or_offset():
    html = generate_html_report([], generated_at="2026-09-22T17:55:00.755469+00:00")
    assert "17:55" in html
    assert "17:55:00" not in html
    assert "755469" not in html
    assert "+00:00" not in html


def test_report_shows_datadog_log_link_for_failed_scenario_with_timestamp():
    results = [
        ScenarioResult(
            set_label="a",
            scenario_name="send_mms_native_bandwidth",
            passed=False,
            error="boom",
            timestamp="2026-09-22T17:55:00+00:00",
        ),
    ]
    html = generate_html_report(results)
    assert "app.datadoghq.com/logs" in html
    assert "View Datadog logs" in html


def test_report_omits_datadog_log_link_for_failed_scenario_without_timestamp():
    results = [
        ScenarioResult(set_label="a", scenario_name="send_mms_native_bandwidth", passed=False, error="boom"),
    ]
    html = generate_html_report(results)
    assert "app.datadoghq.com" not in html


def test_datadog_link_lives_inside_the_logs_artifact_card_not_as_a_separate_pill():
    """Per user feedback (2026-09-23): the Datadog link used to render as
    its own floating pill below the whole ARTIFACTS grid, so a failure
    with no console/network diagnostics captured (e.g. a locator timeout)
    showed a confusing "No logs captured" card right next to an unrelated
    Datadog link outside it. It must render INSIDE the Logs card instead,
    replacing the "No logs captured" placeholder when there's nothing
    else to show there."""
    results = [
        ScenarioResult(
            set_label="a",
            scenario_name="send_mms_native_bandwidth",
            passed=False,
            error="Locator.set_input_files: Timeout 30000ms exceeded.",
            timestamp="2026-09-22T17:55:00+00:00",
        ),
    ]
    html = generate_html_report(results)
    logs_card_start = html.index('<span class="artifact-card-label">Logs</span>')
    logs_card_end = html.index("</div>", logs_card_start)
    logs_card_html = html[logs_card_start:logs_card_end]
    assert "View Datadog logs" in logs_card_html
    assert "No logs captured" not in logs_card_html


def test_report_datadog_query_uses_the_real_execution_id_when_the_scenario_sent_one():
    # The execution_id is the actual UUID sent as message content -- real,
    # backend-visible, and unambiguous. scenario_name is purely an internal
    # test label that never appears in any real log line, so it must not
    # be what the query searches for once a real marker is available.
    results = [
        ScenarioResult(
            set_label="a",
            scenario_name="send_mms_native_bandwidth",
            passed=False,
            error="boom",
            timestamp="2026-09-22T17:55:00+00:00",
            execution_id="33333333-3333-3333-3333-333333333333",
        ),
    ]
    html = generate_html_report(results)
    assert "33333333-3333-3333-3333-333333333333" in html
    assert "query=send_mms_native_bandwidth" not in html


def test_report_datadog_query_omits_scenario_name_when_no_execution_id():
    # Reverses the prior fallback (scenario_name as the query term): confirmed
    # live (2026-09-29) that scenario_name never appears in any real log
    # line, so appending it returned "No matching results found" every
    # time -- strictly worse than no extra term at all, since it reads as
    # "there are no logs" when there actually are (just not matching that
    # bogus token). A pure-UI scenario with no execution_id now searches
    # @service:messaging alone, scoped by the timestamp window.
    results = [
        ScenarioResult(
            set_label="a",
            scenario_name="message_bubble_channel_icon_whatsapp",
            passed=False,
            error="boom",
            timestamp="2026-09-22T17:55:00+00:00",
        ),
    ]
    html = generate_html_report(results)
    link_start = html.index("app.datadoghq.com")
    link_end = html.index('"', link_start)
    datadog_url = html[link_start:link_end]
    assert "message_bubble_channel_icon_whatsapp" not in datadog_url


def test_report_datadog_query_includes_line_id_when_known():
    # @line_id:<id> is a valid, structured Datadog facet -- far more useful
    # than the removed scenario_name fallback for a scenario (e.g. template
    # CRUD) that never sends a message and so has no execution_id.
    results = [
        ScenarioResult(
            set_label="a",
            scenario_name="sms_template_crud",
            passed=False,
            error="boom",
            timestamp="2026-09-22T17:55:00+00:00",
            line_id=46616,
        ),
    ]
    html = generate_html_report(results)
    link_start = html.index("app.datadoghq.com")
    link_end = html.index('"', link_start)
    datadog_url = html[link_start:link_end]
    assert "%40line_id%3A46616" in datadog_url  # @line_id:46616, urlencoded


def test_report_datadog_query_includes_both_line_id_and_execution_id_when_both_known():
    # Not mutually exclusive -- a message-sending scenario that also knows
    # its own line_id gets both facets, tightening the search further.
    results = [
        ScenarioResult(
            set_label="a",
            scenario_name="send_mms_native_bandwidth",
            passed=False,
            error="boom",
            timestamp="2026-09-22T17:55:00+00:00",
            execution_id="33333333-3333-3333-3333-333333333333",
            line_id=46616,
        ),
    ]
    html = generate_html_report(results)
    link_start = html.index("app.datadoghq.com")
    link_end = html.index('"', link_start)
    datadog_url = html[link_start:link_end]
    assert "%40line_id%3A46616" in datadog_url
    assert "33333333-3333-3333-3333-333333333333" in datadog_url


def test_report_datadog_query_scopes_service_with_at_prefix():
    # @service:messaging, not the bare "service:messaging" this project
    # shipped with -- confirmed live (2026-09-29) that the bare form
    # produced "No matching results found" against this org's Datadog
    # index, while @service:messaging returns real logs.
    results = [
        ScenarioResult(
            set_label="a",
            scenario_name="send_mms_native_bandwidth",
            passed=False,
            error="boom",
            timestamp="2026-09-22T17:55:00+00:00",
        ),
    ]
    html = generate_html_report(results)
    assert "%40service%3Amessaging" in html  # @service:messaging, urlencoded


def test_report_omits_datadog_log_link_for_passing_scenario():
    results = [
        ScenarioResult(
            set_label="a", scenario_name="x", passed=True, timestamp="2026-09-22T17:55:00+00:00"
        ),
    ]
    html = generate_html_report(results)
    assert "app.datadoghq.com" not in html


def test_datadog_control_is_a_disabled_span_for_a_passing_scenario():
    """Per user feedback (2026-09-23): the Logs card should always show
    the same View Datadog logs control, not sometimes show it and
    sometimes not -- disabled (greyed out, not a real link) for a pass,
    enabled for a real failure."""
    results = [
        ScenarioResult(set_label="a", scenario_name="x", passed=True, timestamp="2026-09-22T17:55:00+00:00"),
    ]
    html = generate_html_report(results)
    assert '<span class="datadog-link disabled"' in html
    assert "View Datadog logs</span>" in html


def test_datadog_control_is_a_disabled_span_for_a_skipped_scenario():
    results = [
        ScenarioResult(set_label="a", scenario_name="x", passed=False, skipped=True, timestamp="2026-09-22T17:55:00+00:00"),
    ]
    html = generate_html_report(results)
    assert '<span class="datadog-link disabled"' in html


def test_datadog_control_is_an_enabled_link_for_a_real_failure():
    results = [
        ScenarioResult(
            set_label="a", scenario_name="x", passed=False, error="boom", timestamp="2026-09-22T17:55:00+00:00"
        ),
    ]
    html = generate_html_report(results)
    assert '<a class="datadog-link" href="https://app.datadoghq.com' in html
    assert "datadog-link disabled" not in html


def test_report_shows_a_back_to_overview_link_when_given_one():
    results = [ScenarioResult(set_label="a", scenario_name="x", passed=True)]
    html = generate_html_report(results, overview_link="../overview.html")
    assert 'href="../overview.html"' in html
    assert "View History" not in html
    assert "Back to overview" not in html


def test_report_omits_the_back_to_overview_link_when_none_given():
    # e.g. a standalone report generated outside the history/overview flow
    results = [ScenarioResult(set_label="a", scenario_name="x", passed=True)]
    html = generate_html_report(results)
    assert "Back to overview" not in html


def test_write_html_report_forwards_the_overview_link(tmp_path):
    output_path = tmp_path / "report.html"
    results = [ScenarioResult(set_label="a", scenario_name="x", passed=True)]

    write_html_report(results, str(output_path), overview_link="../overview.html")

    assert 'href="../overview.html"' in output_path.read_text()


def test_write_html_report_forwards_generated_at_instead_of_always_using_now(tmp_path):
    output_path = tmp_path / "report.html"
    results = [ScenarioResult(set_label="a", scenario_name="x", passed=True)]

    write_html_report(results, str(output_path), generated_at="2026-09-20T18:19:00+00:00")

    assert "2026-09-20 18:19" in output_path.read_text()


def test_write_html_report_creates_file_and_directories(tmp_path):
    output_path = tmp_path / "nested" / "report.html"
    results = [ScenarioResult(set_label="a", scenario_name="send_sms_native_twilio", passed=True)]

    returned_path = write_html_report(results, str(output_path))

    assert returned_path == str(output_path)
    assert os.path.isfile(output_path)
    assert "send_sms_native_twilio" in output_path.read_text()


def _failed_with_ids(**overrides):
    fields = dict(
        set_label="mms_agent",
        scenario_name="send_mms_native_bandwidth",
        passed=False,
        error="AssertionError: no Sent tick\nsecond line",
        timestamp="2026-11-02T18:36:12.345+00:00",
        execution_id="2f3528ac-b444-4e4b-8f5b-1db37737e675",
        line_id=49459,
        agent_id=289335,
    )
    fields.update(overrides)
    return ScenarioResult(**fields)


def test_failed_check_shows_developer_details_as_copyable_text():
    html = generate_html_report([_failed_with_ids()])

    assert "DEVELOPER DETAILS" in html
    assert "Failed at (UTC): 2026-11-02 18:36:12" in html
    assert "Message UUID: 2f3528ac-b444-4e4b-8f5b-1db37737e675" in html
    assert "Line id: 49459" in html
    assert "Agent id: 289335 (mms_agent)" in html
    assert "Error: AssertionError: no Sent tick" in html and "second line" not in html.split("DEVELOPER DETAILS")[1].split("</pre>")[0]
    assert "1. Log in as agent 289335" in html
    assert "5. Send message  &lt;- failed here" in html
    assert "Copy" in html


def test_developer_details_say_when_an_id_was_not_recorded():
    html = generate_html_report([_failed_with_ids(execution_id=None, line_id=None, agent_id=None)])

    assert "Message UUID: none (this check sent no message)" in html
    assert "Line id: not recorded" in html
    assert "Agent id: not recorded (mms_agent)" in html
    assert "1. Log in as mms_agent" in html


def test_passed_and_skipped_checks_have_no_developer_details():
    html = generate_html_report([
        _failed_with_ids(passed=True, error=None),
        _failed_with_ids(scenario_name="other", passed=False, skipped=True, error="no data"),
    ])

    assert "DEVELOPER DETAILS" not in html


def test_copy_button_falls_back_when_the_clipboard_api_is_missing():
    html = generate_html_report([_failed_with_ids()])

    assert "navigator.clipboard && navigator.clipboard.writeText" in html
    assert "document.execCommand('copy')" in html
