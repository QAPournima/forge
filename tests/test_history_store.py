"""Multi-run overview backing store -- per-run artifact copies (independent

of tmp-artifacts, which the next run overwrites), a JSON index, 15-day
retention pruning, and a overview page listing past runs. Per user
feedback (2026-09-22): keep only 15 days of history to save disk, but let
anyone grab a run's full report+screenshots+videos as a local zip before
it ages out.
"""

import json
import os
import zipfile

from frontend_test.history_store import (
    list_days,
    list_runs,
    persist_suite_results,
    prune_old_media,
    prune_old_runs,
    record_run,
    should_persist_suite,
    write_overview,
)
from frontend_test.runner import ScenarioResult


def _make_video(tmp_path, name="set.webm", content=b"fakewebmdata"):
    video = tmp_path / "tmp-artifacts" / name
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(content)
    return str(video)


def _make_screenshot(tmp_path, name="shot.png"):
    shot = tmp_path / "tmp-artifacts" / name
    shot.parent.mkdir(parents=True, exist_ok=True)
    shot.write_bytes(b"\x89PNG\r\n\x1a\nfakepngdata")
    return str(shot)


def test_record_run_returns_correct_counts_and_score(tmp_path):
    results = [
        ScenarioResult(set_label="a", scenario_name="x", passed=True),
        ScenarioResult(set_label="a", scenario_name="y", passed=True),
        ScenarioResult(set_label="a", scenario_name="z", passed=False, error="boom"),
    ]
    summary = record_run(results, history_dir=str(tmp_path / "history"), recorded_at="2026-09-22T18:00:00+00:00")

    assert summary.total == 3
    assert summary.passed == 2
    assert summary.failed == 1
    assert summary.skipped == 0
    assert summary.score == 67


def test_record_run_writes_a_self_contained_report_for_that_run(tmp_path):
    results = [ScenarioResult(set_label="sms_agent", scenario_name="send_sms_native_twilio", passed=True)]
    history_dir = str(tmp_path / "history")

    summary = record_run(results, history_dir=history_dir, recorded_at="2026-09-22T18:00:00+00:00")

    report_path = os.path.join(history_dir, summary.run_id, "report.html")
    assert os.path.isfile(report_path)
    assert "send_sms_native_twilio" in open(report_path).read()


def test_record_runs_own_report_links_back_to_the_overview(tmp_path):
    results = [ScenarioResult(set_label="a", scenario_name="x", passed=True)]
    history_dir = str(tmp_path / "history")

    summary = record_run(results, history_dir=history_dir, recorded_at="2026-09-20T18:19:00+00:00")

    report_path = os.path.join(history_dir, summary.run_id, "report.html")
    # relative from history/<run_id>/report.html back up to history/overview.html
    assert 'href="../overview.html"' in open(report_path).read()


def test_record_runs_own_report_shows_the_runs_actual_recorded_at_not_now(tmp_path):
    results = [ScenarioResult(set_label="a", scenario_name="x", passed=True)]
    history_dir = str(tmp_path / "history")

    summary = record_run(results, history_dir=history_dir, recorded_at="2026-09-20T18:19:00+00:00")

    report_path = os.path.join(history_dir, summary.run_id, "report.html")
    assert "2026-09-20 18:19" in open(report_path).read()


def test_record_run_does_not_let_same_named_screenshots_from_different_sets_collide(tmp_path):
    """runner.py names the onboarding-failure screenshot the same
    ("onboarding-failure.png") in every scenario set's own artifacts_dir --
    record_run must not flatten both into the same shared run_dir filename,
    or one set's evidence silently overwrites another's (confirmed real via
    Qodo review, 2026-09-28)."""
    shot_a = tmp_path / "tmp-artifacts" / "set-a" / "onboarding-failure.png"
    shot_a.parent.mkdir(parents=True, exist_ok=True)
    shot_a.write_bytes(b"A")
    shot_b = tmp_path / "tmp-artifacts" / "set-b" / "onboarding-failure.png"
    shot_b.parent.mkdir(parents=True, exist_ok=True)
    shot_b.write_bytes(b"B")

    results = [
        ScenarioResult(set_label="set_a", scenario_name="onboarding", passed=False, screenshot_path=str(shot_a)),
        ScenarioResult(set_label="set_b", scenario_name="onboarding", passed=False, screenshot_path=str(shot_b)),
    ]
    history_dir = str(tmp_path / "history")

    summary = record_run(results, history_dir=history_dir, recorded_at="2026-09-22T18:00:00+00:00")

    run_dir = os.path.join(history_dir, summary.run_id)
    copied_pngs = [f for f in os.listdir(run_dir) if f.endswith(".png")]
    assert len(copied_pngs) == 2  # both survive -- neither overwrote the other
    contents = {open(os.path.join(run_dir, f), "rb").read() for f in copied_pngs}
    assert contents == {b"A", b"B"}


def test_record_run_copies_video_into_the_run_folder_so_it_survives_the_next_runs_artifact_overwrite(tmp_path):
    original_video = _make_video(tmp_path)
    results = [
        ScenarioResult(
            set_label="sms_agent", scenario_name="send_sms_native_twilio", passed=True, video_path=original_video
        )
    ]
    history_dir = str(tmp_path / "history")

    summary = record_run(results, history_dir=history_dir, recorded_at="2026-09-22T18:00:00+00:00")

    # Simulate the NEXT run overwriting tmp-artifacts (runner.py reuses the
    # same paths every run -- see runner.py's module docstring) -- the
    # history copy must be unaffected.
    with open(original_video, "wb") as f:
        f.write(b"OVERWRITTEN by next run")

    run_video_path = os.path.join(history_dir, summary.run_id, "sms_agent-recording.webm")
    assert os.path.isfile(run_video_path)
    assert open(run_video_path, "rb").read() == b"fakewebmdata"


def test_record_run_creates_a_downloadable_zip_with_report_and_artifacts(tmp_path):
    video = _make_video(tmp_path)
    screenshot = _make_screenshot(tmp_path)
    results = [
        ScenarioResult(
            set_label="sms_agent",
            scenario_name="send_sms_native_twilio",
            passed=True,
            screenshot_path=screenshot,
            video_path=video,
        )
    ]
    history_dir = str(tmp_path / "history")

    summary = record_run(results, history_dir=history_dir, recorded_at="2026-09-22T18:00:00+00:00")

    zip_path = os.path.join(history_dir, summary.run_id, "download.zip")
    assert os.path.isfile(zip_path)
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        assert "report.html" in names
        assert "sms_agent-recording.webm" in names
        assert "sms-agent-shot.png" in names  # set-label-prefixed -- see the collision-guard test
        assert "download.zip" not in names  # must not zip itself


def test_record_run_appends_to_a_persistent_index(tmp_path):
    history_dir = str(tmp_path / "history")
    record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-20T18:00:00+00:00",
    )
    record_run(
        [ScenarioResult(set_label="a", scenario_name="y", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-22T18:00:00+00:00",
    )

    index_path = os.path.join(history_dir, "index.json")
    assert os.path.isfile(index_path)
    index = json.load(open(index_path))
    assert len(index) == 2


def test_list_runs_returns_newest_first(tmp_path):
    history_dir = str(tmp_path / "history")
    older = record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-20T18:00:00+00:00",
    )
    newer = record_run(
        [ScenarioResult(set_label="a", scenario_name="y", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-22T18:00:00+00:00",
    )

    runs = list_runs(history_dir)

    assert [r.run_id for r in runs] == [newer.run_id, older.run_id]


def test_prune_old_runs_deletes_runs_older_than_retention_and_keeps_recent(tmp_path):
    history_dir = str(tmp_path / "history")
    old_run = record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-01T00:00:00+00:00",  # 21 days before "now" below
    )
    recent_run = record_run(
        [ScenarioResult(set_label="a", scenario_name="y", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-20T00:00:00+00:00",  # 2 days before "now" below
    )

    removed = prune_old_runs(history_dir, now="2026-09-22T00:00:00+00:00", retention_days=15)

    assert removed == [old_run.run_id]
    assert not os.path.isdir(os.path.join(history_dir, old_run.run_id))
    assert os.path.isdir(os.path.join(history_dir, recent_run.run_id))
    remaining_ids = [r.run_id for r in list_runs(history_dir)]
    assert remaining_ids == [recent_run.run_id]


def test_list_days_groups_and_aggregates_runs_by_calendar_day(tmp_path):
    history_dir = str(tmp_path / "history")
    record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-20T09:00:00+00:00",
    )
    record_run(
        [ScenarioResult(set_label="a", scenario_name="y", passed=False, error="boom")],
        history_dir=history_dir,
        recorded_at="2026-09-20T18:00:00+00:00",  # same day as above, different run (e.g. hourly schedule)
    )
    record_run(
        [ScenarioResult(set_label="a", scenario_name="z", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-22T18:00:00+00:00",
    )

    days = list_days(history_dir)

    assert [d.day for d in days] == ["2026-09-22", "2026-09-20"]  # newest day first
    sept_20 = days[1]
    assert sept_20.total_runs == 2
    assert sept_20.total == 2
    assert sept_20.passed == 1
    assert sept_20.failed == 1


def test_write_overview_title_is_title_case(tmp_path):
    history_dir = str(tmp_path / "history")
    os.makedirs(history_dir, exist_ok=True)
    html = open(write_overview(history_dir)).read()
    assert "Frontend-Messaging-Canary" in html
    assert "Run History" not in html


def test_write_overview_labels_the_trend_chart_stability_history(tmp_path):
    history_dir = str(tmp_path / "history")
    record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-20T18:00:00+00:00",
    )
    html = open(write_overview(history_dir)).read()
    assert "STABILITY HISTORY" in html


def test_write_overview_has_one_day_row_per_day_linking_to_that_days_runs(tmp_path):
    history_dir = str(tmp_path / "history")
    run_a = record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-20T18:00:00+00:00",
    )
    run_b = record_run(
        [ScenarioResult(set_label="a", scenario_name="y", passed=False, error="boom")],
        history_dir=history_dir,
        recorded_at="2026-09-22T18:00:00+00:00",
    )

    overview_path = write_overview(history_dir)
    html = open(overview_path).read()

    assert 'href="days/2026-09-20.html"' in html
    assert 'href="days/2026-09-22.html"' in html
    assert "Download report + screenshots + videos" not in html
    assert "View report" not in html

    day_a = open(os.path.join(history_dir, "days", "2026-09-20.html")).read()
    day_b = open(os.path.join(history_dir, "days", "2026-09-22.html")).read()
    assert f'href="../{run_a.run_id}/report.html"' in day_a
    assert f'href="../{run_a.run_id}/download.zip"' in day_a
    assert f'href="../{run_b.run_id}/report.html"' in day_b
    assert f'href="../{run_b.run_id}/download.zip"' in day_b
    assert run_b.run_id not in day_a
    assert run_a.run_id not in day_b


def test_write_overview_default_selects_the_newest_day(tmp_path):
    history_dir = str(tmp_path / "history")
    record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-20T18:00:00+00:00",
    )
    record_run(
        [ScenarioResult(set_label="a", scenario_name="y", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-22T18:00:00+00:00",
    )

    html = open(write_overview(history_dir)).read()

    assert 'class="day-row' not in html
    assert 'class="day-detail-panel' not in html
    assert 'id="days-table-daily"' in html


def test_write_overview_includes_a_sort_control(tmp_path):
    history_dir = str(tmp_path / "history")
    record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-20T18:00:00+00:00",
    )

    html = open(write_overview(history_dir)).read()

    assert "sortDays" not in html
    assert 'id="view-test-runs"' in html


def test_write_overview_shows_aggregate_stat_tiles(tmp_path):
    history_dir = str(tmp_path / "history")
    record_run(
        [
            ScenarioResult(set_label="a", scenario_name="p1", passed=True),
            ScenarioResult(set_label="a", scenario_name="f1", passed=False, error="boom"),
        ],
        history_dir=history_dir,
        recorded_at="2026-09-20T18:00:00+00:00",
    )
    record_run(
        [
            ScenarioResult(set_label="a", scenario_name="p2", passed=True),
            ScenarioResult(set_label="a", scenario_name="s1", passed=False, skipped=True),
        ],
        history_dir=history_dir,
        recorded_at="2026-09-22T18:00:00+00:00",
    )

    html = write_overview(history_dir)
    content = open(html).read()

    assert "Total runs" in content
    assert ">2<" in content  # 2 runs total
    assert "Avg score" in content
    assert "Total passed" in content
    assert "Total failed" in content
    assert "Total skipped" in content


def test_write_overview_includes_a_score_trend_chart_with_one_bar_per_day(tmp_path):
    history_dir = str(tmp_path / "history")
    # Two runs on 2026-09-20 (e.g. an hourly schedule) must collapse to ONE
    # bar for that day, not two -- the trend chart is day-grain, matching
    # the rest of the overview's day rollup.
    record_run(
        [ScenarioResult(set_label="a", scenario_name="x0", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-20T09:00:00+00:00",
    )
    record_run(
        [ScenarioResult(set_label="a", scenario_name="x1", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-20T18:00:00+00:00",
    )
    record_run(
        [ScenarioResult(set_label="a", scenario_name="x2", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-22T18:00:00+00:00",
    )

    html = write_overview(history_dir)
    content = open(html).read()

    assert 'class="score-trend"' in content
    assert content.count("data-day-bar=") == 2  # one column per DAY, not per run


def test_score_trend_chart_shows_the_score_and_date_directly_on_each_bar(tmp_path):
    # Per user feedback (2026-09-23): a hover-only tooltip isn't enough --
    # both the score and which day a bar covers must be visible without
    # hovering.
    history_dir = str(tmp_path / "history")
    record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-20T18:00:00+00:00",
    )
    record_run(
        [ScenarioResult(set_label="a", scenario_name="y", passed=False, error="boom")],
        history_dir=history_dir,
        recorded_at="2026-09-22T18:00:00+00:00",
    )

    content = open(write_overview(history_dir)).read()

    assert content.count("<text") >= 4  # a score label + a date label per bar, for 2 bars
    assert "100%" in content
    assert "0%" in content
    assert "09-20" in content
    assert "09-22" in content


def test_write_overview_daily_runs_table_lists_newest_run_first_and_views_the_report(tmp_path):
    history_dir = str(tmp_path / "history")
    older = record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-20T18:00:00+00:00",
    )
    newer = record_run(
        [ScenarioResult(set_label="a", scenario_name="y", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-22T20:58:00+00:00",
    )

    html = open(write_overview(history_dir, now="2026-09-22T21:00:00+00:00")).read()

    assert 'id="view-test-runs"' in html
    assert "Today's run" in html
    assert "Test Run" in html
    assert "Daily Runs (last" not in html
    assert f'href="{newer.run_id}/report.html">View</a>' in html
    assert 'href="days/2026-09-22.html"' in html
    assert 'href="days/2026-09-20.html"' in html
    assert html.index("days/2026-09-22.html") < html.index("days/2026-09-20.html")
    assert html.count(f'href="{newer.run_id}/report.html"') == 1
    assert html.count(f'href="{older.run_id}/report.html"') == 0
    assert "Latest" in html
    assert 'id="runs-table-overview"' in html
    assert 'id="days-table-daily"' in html
    assert "Page 1 of 1" in html

    day_html = open(os.path.join(history_dir, "days", "2026-09-22.html")).read()
    assert f'href="../{newer.run_id}/report.html">View</a>' in day_html
    assert older.run_id not in day_html
    assert "Test Run History" in day_html


def test_day_page_lists_every_run_from_that_day(tmp_path):
    history_dir = str(tmp_path / "history")
    morning = record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-22T09:00:00+00:00",
    )
    evening = record_run(
        [ScenarioResult(set_label="a", scenario_name="y", passed=False, error="boom")],
        history_dir=history_dir,
        recorded_at="2026-09-22T20:58:00+00:00",
    )
    write_overview(history_dir)
    html = open(os.path.join(history_dir, "days", "2026-09-22.html")).read()
    assert html.index(evening.run_id) < html.index(morning.run_id)
    assert f'href="../{evening.run_id}/report.html">View</a>' in html
    assert f'href="../{morning.run_id}/report.html">View</a>' in html
    assert "2 run(s) on this day" in html
    assert "sortRuns('desc')" in html
    assert "sortRuns('asc')" in html
    assert 'data-added="2026-09-22T20:58:00+00:00"' in html
    assert 'data-added="2026-09-22T09:00:00+00:00"' in html


def test_write_overview_todays_run_is_empty_when_no_run_is_from_today(tmp_path):
    history_dir = str(tmp_path / "history")
    record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-20T18:00:00+00:00",
    )
    html = open(write_overview(history_dir, now="2026-09-23T12:00:00+00:00")).read()
    assert "Today's run" in html
    assert "No runs recorded today." in html


def test_write_overview_omits_settings_nav(tmp_path):
    history_dir = str(tmp_path / "history")
    record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-22T18:00:00+00:00",
    )
    html = open(write_overview(history_dir)).read()
    assert 'data-nav="settings"' not in html
    assert 'id="view-settings"' not in html


def test_record_run_report_includes_download_zip_link(tmp_path):
    history_dir = str(tmp_path / "history")
    summary = record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-22T18:00:00+00:00",
    )
    report = open(os.path.join(history_dir, summary.run_id, "report.html")).read()
    assert 'href="download.zip"' in report
    assert "Download report" in report


def test_write_overview_shows_empty_state_when_no_runs_exist(tmp_path):
    history_dir = str(tmp_path / "history")
    os.makedirs(history_dir, exist_ok=True)

    overview_path = write_overview(history_dir)

    assert "No runs yet" in open(overview_path).read()


def test_should_persist_suite_ignores_skip_only_sessions():
    skipped = [ScenarioResult(set_label="skipped", scenario_name="x", passed=False, skipped=True)]
    ran = [ScenarioResult(set_label="a", scenario_name="x", passed=True)]
    assert should_persist_suite(skipped) is False
    assert should_persist_suite(ran) is True


def test_persist_suite_results_writes_report_and_overview(tmp_path):
    history_dir = str(tmp_path / "history")
    path = persist_suite_results(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True, duration_ms=4500)],
        history_dir=history_dir,
        now="2026-09-22T18:00:00+00:00",
    )
    assert path == os.path.join(history_dir, "overview.html")
    assert os.path.isfile(path)
    runs = list_runs(history_dir)
    assert len(runs) == 1
    assert os.path.isfile(os.path.join(history_dir, runs[0].run_id, "report.html"))


def test_prune_old_media_keeps_only_the_n_most_recent_runs_media(tmp_path):
    """Revised 2026-09-28: age-based ("older than 1 day") retention still let
    a full day's accumulated media hit ~950MB compressed at this project's
    actual ~hourly schedule -- over GitLab Pages' own deploy-artifact size
    cap (a tighter, separate limit from the CI job artifact upload's 413
    threshold). Bounding by RUN COUNT instead keeps this small regardless of
    how often the schedule actually fires."""
    history_dir = str(tmp_path / "history")
    older_run = record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-22T10:00:00+00:00",
    )
    newest_run = record_run(
        [ScenarioResult(set_label="a", scenario_name="y", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-22T11:00:00+00:00",  # same day, later run -- still gets pruned
    )

    pruned = prune_old_media(history_dir, keep_latest=1)

    assert pruned == [older_run.run_id]
    assert not os.path.isdir(os.path.join(history_dir, older_run.run_id))
    assert os.path.isdir(os.path.join(history_dir, newest_run.run_id))
    # Trend data (index entries) survives media pruning -- only the JSON-index
    # cutoff (prune_old_runs, DEFAULT_RETENTION_DAYS) removes those.
    remaining_ids = {r.run_id for r in list_runs(history_dir)}
    assert remaining_ids == {older_run.run_id, newest_run.run_id}


def test_prune_old_media_default_keeps_the_5_most_recent_runs(tmp_path):
    history_dir = str(tmp_path / "history")
    runs = [
        record_run(
            [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
            history_dir=history_dir,
            recorded_at=f"2026-09-22T{10 + i:02d}:00:00+00:00",
        )
        for i in range(6)  # 6 runs, one more than the default keep count
    ]

    pruned = prune_old_media(history_dir)

    assert pruned == [runs[0].run_id]  # only the oldest of the 6
    for run in runs[1:]:
        assert os.path.isdir(os.path.join(history_dir, run.run_id))


def test_prune_old_media_orders_by_actual_instant_not_by_string_sort_across_tz_offsets(tmp_path):
    """Qodo review on MR !20 (2026-09-28): prune_old_media sorted raw
    recorded_at strings instead of comparing them as timezone-aware instants.
    "2026-09-22T10:00:00+02:00" (08:00 UTC) sorts lexicographically AFTER
    "2026-09-22T09:30:00+00:00" (09:30 UTC) despite being 90 minutes earlier
    -- a naive string sort keeps the wrong run."""
    history_dir = str(tmp_path / "history")
    truly_older_run = record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-22T10:00:00+02:00",  # 08:00 UTC
    )
    truly_newer_run = record_run(
        [ScenarioResult(set_label="a", scenario_name="y", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-22T09:30:00+00:00",  # 09:30 UTC -- actually later
    )

    pruned = prune_old_media(history_dir, keep_latest=1)

    assert pruned == [truly_older_run.run_id]
    assert not os.path.isdir(os.path.join(history_dir, truly_older_run.run_id))
    assert os.path.isdir(os.path.join(history_dir, truly_newer_run.run_id))


def test_persist_suite_results_prunes_every_earlier_runs_media_but_keeps_its_index_entry(tmp_path):
    history_dir = str(tmp_path / "history")
    for i in range(6):  # one more than the default keep-latest count (5)
        persist_suite_results(
            [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
            history_dir=history_dir,
            now=f"2026-09-22T{10 + i:02d}:00:00+00:00",
        )

    runs = list_runs(history_dir)  # newest first
    assert not os.path.isdir(os.path.join(history_dir, runs[-1].run_id))  # oldest -- media pruned
    assert os.path.isdir(os.path.join(history_dir, runs[0].run_id))  # newest -- media kept
    remaining_ids = {r.run_id for r in runs}
    assert runs[-1].run_id in remaining_ids  # index entry survives regardless


def test_daily_runs_table_replaces_view_and_download_once_media_has_been_pruned(tmp_path):
    history_dir = str(tmp_path / "history")
    old_run = record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-20T00:00:00+00:00",
    )
    record_run(  # a newer run is what actually triggers old_run's media to be pruned
        [ScenarioResult(set_label="a", scenario_name="y", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-22T00:00:00+00:00",
    )
    prune_old_media(history_dir, keep_latest=1)

    write_overview(history_dir, now="2026-09-22T00:00:00+00:00")

    day_html = open(os.path.join(history_dir, "days", "2026-09-20.html")).read()
    assert f'{old_run.run_id}/report.html' not in day_html
    assert f'{old_run.run_id}/download.zip' not in day_html
    assert "Media expired" in day_html


def test_overview_topbar_explains_only_the_latest_runs_are_downloadable(tmp_path):
    history_dir = str(tmp_path / "history")
    record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-22T18:00:00+00:00",
    )
    html = open(write_overview(history_dir)).read()
    assert "Only the 5 most recent runs keep their screenshots/videos/report for download" in html


def test_day_page_explains_older_runs_are_stats_only(tmp_path):
    history_dir = str(tmp_path / "history")
    record_run(
        [ScenarioResult(set_label="a", scenario_name="x", passed=True)],
        history_dir=history_dir,
        recorded_at="2026-09-20T18:00:00+00:00",
    )
    write_overview(history_dir)
    day_html = open(os.path.join(history_dir, "days", "2026-09-20.html")).read()
    assert "stats only" in day_html.lower()


def test_persist_suite_results_does_nothing_for_skip_only_results(tmp_path):
    history_dir = str(tmp_path / "history")
    path = persist_suite_results(
        [ScenarioResult(set_label="skipped", scenario_name="x", passed=False, skipped=True)],
        history_dir=history_dir,
        now="2026-09-22T18:00:00+00:00",
    )
    assert path is None
    assert not os.path.isdir(history_dir)


def test_write_overview_average_duration_delta_uses_previous_period(tmp_path):
    history_dir = str(tmp_path / "history")
    record_run(
        [ScenarioResult(set_label="a", scenario_name="old", passed=True, duration_ms=10000)],
        history_dir=history_dir,
        recorded_at="2026-09-10T18:00:00+00:00",
    )
    record_run(
        [ScenarioResult(set_label="a", scenario_name="new", passed=True, duration_ms=4000)],
        history_dir=history_dir,
        recorded_at="2026-09-22T18:00:00+00:00",
    )
    html = open(write_overview(history_dir)).read()
    assert "Average Duration" in html
    assert "vs previous 15 days" in html
    assert "s vs previous 15 days" in html


def test_record_run_writes_results_json_with_run_folder_file_names(tmp_path):
    shot, video, trace = (tmp_path / "shot.png", tmp_path / "rec.webm", tmp_path / "t-trace.zip")
    for f in (shot, video, trace):
        f.write_bytes(b"x")
    results = [
        ScenarioResult(set_label="wa agent", scenario_name="send_whatsapp", passed=True,
                       screenshot_path=str(shot), video_path=str(video)),
        ScenarioResult(set_label="wa agent", scenario_name="send_whatsapp_document", passed=False, error="boom",
                       screenshot_path=str(shot), video_path=str(video), trace_path=str(trace)),
    ]
    history_dir = tmp_path / "history"

    summary = record_run(results, history_dir=str(history_dir), recorded_at="2026-11-03T16:20:00+00:00")

    run_dir = history_dir / summary.run_id
    data = json.loads((run_dir / "results.json").read_text())
    assert [r["scenario_name"] for r in data] == ["send_whatsapp", "send_whatsapp_document"]
    for r in data:
        for key in ("screenshot_path", "video_path"):
            assert "/" not in r[key] and (run_dir / r[key]).is_file()
        assert r["category"] and r["category_description"]
    assert data[0]["trace_path"] is None and data[0]["developer_details"] is None
    assert (run_dir / data[1]["trace_path"]).is_file()
    assert "send_whatsapp_document" in data[1]["developer_details"] and data[1]["error"] == "boom"


def test_results_json_keeps_the_test_file_of_each_result(tmp_path):
    from dataclasses import asdict

    from frontend_test.history_store import _write_results_json
    from frontend_test.runner import ScenarioResult

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    _write_results_json([ScenarioResult("sms", "send_sms_twilio_keypad", True, test_file="tests/test_send_sms_live.py")],
                        str(run_dir))
    assert json.loads((run_dir / "results.json").read_text())[0]["test_file"] == "tests/test_send_sms_live.py"
