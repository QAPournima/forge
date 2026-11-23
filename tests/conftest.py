"""Session-wide pytest hooks.

Per user decision (2026-09-23): exactly TWO Slack messages per real run,
not one thread per category (20+ messages) and not silent in between --

1. pytest_collection_modifyitems posts ONE "run started" notice right
   after collection, before any scenario executes.
2. pytest_sessionfinish posts ONE "run finished" summary -- overall
   pass/fail/skip counts, plus a link to the overview/report (once
   GitLab Pages is live, via CANARY_OVERVIEW_BASE_URL -- see
   .gitlab-ci.yml) or the files attached directly otherwise.

Both are gated the SAME way should_persist_suite already gates the
overview write: a session where every collected *_live.py test is going
to be skipped (missing credentials, unprovisioned Legos data, etc.) stays
completely silent -- no "started", no "finished". Previously the
"finished" post fired for skip-only sessions too (an inconsistency with
the overview-write guard that's part of why real Slack messages kept
showing up "unexpectedly" from ordinary local runs); this closes that gap
rather than just moving it.

pytest_sessionfinish also writes this run into history_store (record_run
+ prune_old_runs + write_overview) so the per-run report.html and the
overview.html this suite already builds and tests actually get produced
by a real run, not only by calling those functions directly from a unit
test.

pytest_runtest_logreport records a skipped ScenarioResult for every
skipped *_live.py test (e.g. a Legos target with no data yet), so skips
are visible in the overview/Slack too -- not just silent locally.

Both Slack steps silently do nothing if SLACK_BOT_TOKEN/SLACK_CHANNEL
aren't set (e.g. a contributor without those secrets running the suite
locally). All three hooks do nothing if no real scenario ran at all (e.g.
only unit tests were selected -- see test_runner.py's autouse fixture,
which keeps its fake results out of ALL_RESULTS in the first place, but
this guard covers the "zero live tests were even collected" case too).

Also gated on _should_notify() (2026-09-23): a casual local `pytest`
invocation of the live suite can get killed or interrupted mid-run
(Ctrl+C, an editor's auto-rerun-on-save watcher restarting it, etc.) --
confirmed live via a real Slack channel showing several "run started"
notices in the same minute with no matching "finished" summary, because
a killed process never reaches pytest_sessionfinish to post one; there
is no code fix for that, a killed process cannot run its own cleanup
hook. Posting only happens when GitLab CI set CI=true (a real scheduled/
triggered pipeline run, in practice far less likely to be interrupted
mid-flow) or when CANARY_NOTIFY=1 is explicitly set for a deliberate
local live check.
"""

import json
import os
from pathlib import Path

import pytest
from dotenv import load_dotenv


def _remember_skip(item, report) -> None:
    """A skipped check still gets a report row, with the reason and no browser evidence."""
    run_dir = os.environ.get("QH_RUN_DIR")
    if not run_dir:
        return
    path = Path(run_dir) / "evidence.json"
    items = json.loads(path.read_text()) if path.exists() else []
    if any(row.get("nodeid") == item.nodeid for row in items):
        return
    reason = report.longrepr[-1] if isinstance(report.longrepr, tuple) and report.longrepr else report.longrepr
    items.append({"nodeid": item.nodeid, "video": None, "screenshot": None, "trace": None,
                  "duration_ms": 0, "passed": False, "error": str(reason or "Skipped").strip()})
    path.write_text(json.dumps(items))


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    setattr(item, "rep_" + report.when, report)
    if report.skipped:
        _remember_skip(item, report)

from frontend_test.history_store import DEFAULT_HISTORY_DIR, list_runs, persist_suite_results, should_persist_suite
from frontend_test.runner import ALL_RESULTS, ScenarioResult

load_dotenv()


def _history_dir() -> str:
    return os.environ.get("CANARY_HISTORY_DIR", DEFAULT_HISTORY_DIR)


def _slack_creds_present() -> bool:
    return bool(os.environ.get("SLACK_BOT_TOKEN") and os.environ.get("SLACK_CHANNEL"))


def _should_notify() -> bool:
    """Real CI run (GitLab sets CI=true in every job) or an explicit local
    opt-in -- see module docstring for why an ordinary local pytest
    invocation of the live suite must NOT post by default."""
    if os.environ.get("QH_REQUEST_ID"):
        return False  # QualityHub posts its own reply in the request's thread
    return os.environ.get("CI") == "true" or os.environ.get("CANARY_NOTIFY") == "1"


def _will_actually_run(item) -> bool:
    """A skipif marker's condition is already evaluated to a concrete bool
    by collection time (it's evaluated when the module defining
    `pytestmark = pytest.mark.skipif(condition, ...)` is imported) -- read
    it directly instead of guessing from the nodeid alone, so a Legos-style
    test that's always skipped locally doesn't count toward "will this
    session actually produce a real result"."""
    marker = item.get_closest_marker("skipif")
    if marker is None or not marker.args:
        return True
    return not bool(marker.args[0])


def pytest_collection_modifyitems(session, config, items):
    live_items = [item for item in items if "_live" in item.nodeid]
    live_count = sum(1 for item in live_items if _will_actually_run(item))
    if live_count == 0 or not _slack_creds_present() or not _should_notify():
        return

    from frontend_test.slack_notifier import send_run_started_notice

    try:
        send_run_started_notice(live_count)
    except Exception as e:  # noqa: BLE001 -- must never fail collection over a Slack error
        print(f"\n[conftest] Failed to post run-started notice to Slack: {e}")


def pytest_runtest_logreport(report):
    """Records a skipped ScenarioResult for every skipped *_live.py test
    (e.g. pytest.mark.skipif when a target has no data yet, like Legos),
    so it shows up in the Slack summary too -- per user feedback
    (2026-09-20): a skip needs to be visible there, not just silent
    locally, so if a real staging fixture later gets deleted or changed
    (turning a passing scenario into a skip), that's something you'd
    actually notice in the channel instead of it quietly dropping out of
    coverage. Scoped to "_live" test modules only, so an unrelated skip
    elsewhere in the suite doesn't get miscategorized as a canary scenario.
    """
    if report.when != "setup" or not report.skipped:
        return
    if "_live" not in report.nodeid:
        return

    reason = ""
    if isinstance(report.longrepr, tuple) and len(report.longrepr) == 3:
        reason = str(report.longrepr[2])
    elif report.longrepr:
        reason = str(report.longrepr)
    reason = reason.replace("Skipped: ", "").strip()

    scenario_name = report.nodeid.split("::")[-1]
    ALL_RESULTS.append(
        ScenarioResult(set_label="skipped", scenario_name=scenario_name, passed=False, skipped=True, error=reason,
                       test_file=report.nodeid.split("::")[0])
    )


def pytest_sessionfinish(session, exitstatus):
    if not ALL_RESULTS:
        return

    results = list(ALL_RESULTS)
    history_dir = _history_dir()

    persisted_this_run = False
    try:
        path = persist_suite_results(results, history_dir=history_dir)
        if path:
            print(f"\n[conftest] Overview written to {path}")
            persisted_this_run = True
    except Exception as e:  # noqa: BLE001 -- a overview write failure must never fail the test run itself
        print(f"\n[conftest] Failed to write overview/report: {e}")

    if not _slack_creds_present() or not should_persist_suite(results) or not _should_notify():
        return

    from frontend_test.slack_notifier import send_single_run_summary

    # Only look up a report for THIS run's own results when persisting it
    # actually succeeded above -- otherwise list_runs' latest entry is some
    # OLDER run, and pointing report_url/report_path at it (Qodo review
    # finding, 2026-09-25) both mislinks the report and, via
    # send_single_run_summary's "report_url set -> skip video upload"
    # rule, would suppress this run's video with no report anywhere
    # actually containing it.
    latest_run = next(iter(list_runs(history_dir)), None) if persisted_this_run else None
    base_url = os.environ.get("CANARY_OVERVIEW_BASE_URL")  # e.g. https://ci.example.com/qa/Frontend_Test, once GitLab Pages is live -- see .gitlab-ci.yml
    # The overview itself is a cross-run rollup, not specific to this run's
    # own videos -- still safe to link even when persisting this run failed.
    overview_url = f"{base_url}/overview.html" if base_url else None
    report_url = f"{base_url}/{latest_run.run_id}/report.html" if base_url and latest_run else None
    report_path = os.path.join(history_dir, latest_run.run_id, "report.html") if latest_run else None
    overview_path = os.path.join(history_dir, "overview.html")

    try:
        send_single_run_summary(
            results,
            report_path=report_path,
            overview_path=overview_path,
            report_url=report_url,
            overview_url=overview_url,
        )
    except Exception as e:  # noqa: BLE001 -- a Slack posting failure must never fail the test run itself
        print(f"\n[conftest] Failed to post results to Slack: {e}")
