"""Validate runs with AI-written tests: what the run covers, the split, and the limits shown right after planning."""

import json

from ondemand.catalog import canary_suite
from ondemand.runners import GitLabRunner
from ondemand.store import Store

from test_canary_poc import FakeGitLab
from test_validate import MR, PlanGitLab, ask, watching

LIMIT = {"kind": "data", "reason": "no <line> yet"}


def plan_with(rows, tests=("tests/a_live.py",)):
    scenarios = [dict({"category": "edge", "priority": "P2", "catalog_id": None}, **r) for r in rows]
    return {"ticket": "MES-000", "summary": "s", "mrs": [], "plan": {"scenarios": scenarios}, "tests": list(tests)}


ROWS = [
    {"id": "S-01", "title": "Catalog one", "priority": "P1", "catalog_id": "x", "test": "tests/a_live.py"},
    {"id": "S-02", "title": "Emoji <b>", "priority": "P1"},
    {"id": "S-03", "title": "Long name", "priority": "P2"},
    {"id": "S-04", "title": "Other line", "priority": "P2", "limit": LIMIT},
    {"id": "S-05", "title": "Webhook", "category": "signal", "priority": "P3"},
]


def run_for(tmp_path, plan):
    svc, gitlab, slack = watching(tmp_path, PlanGitLab(plan))
    ask(svc, slack, f"qualityhub validate <{MR}> storefront web")
    gitlab.scripted = ["success"]
    svc.validator.poll()
    return svc, gitlab, slack


def test_the_run_keeps_the_catalog_tests_and_counts_the_ai_written_rows(tmp_path):
    svc, gitlab, slack = run_for(tmp_path, plan_with(ROWS))
    req = svc.store.by_form(svc.channel, "reply.ts")
    assert req.tests == ("tests/a_live.py",) and req.ai_part is None
    assert [r["id"] for r in req.ai_rows] == ["S-02", "S-03"]
    assert req.ai_rows[0] == {"id": "S-02", "title": "Emoji <b>", "priority": "P1"}
    assert "2 AI-written" in req.plan_note and "1 automated" in req.plan_note


def test_not_run_lists_only_limit_and_signal_rows(tmp_path):
    svc, _, _ = run_for(tmp_path, plan_with(ROWS))
    req = svc.store.by_form(svc.channel, "reply.ts")
    assert len(req.not_run) == 2 and req.not_run[0].startswith("S-04 Other line: Skipped: Limitation to run with data")
    assert req.not_run[1] == "Webhook"


def test_a_plan_with_only_ai_rows_still_starts_a_run(tmp_path):
    svc, gitlab, _ = run_for(tmp_path, plan_with(ROWS[1:3], tests=()))
    req = svc.store.by_form(svc.channel, "reply.ts")
    assert req.tests == () and len(req.ai_rows) == 2
    assert "QH_TESTS" not in gitlab.created[-1]["variables"] and gitlab.created[-1]["variables"]["QH_PLAN_JOB"] == "700"


def test_limits_are_posted_on_the_card_one_line_each_and_escaped(tmp_path):
    svc, _, slack = run_for(tmp_path, plan_with(ROWS))
    card = json.dumps(slack.updates[-1]["blocks"], ensure_ascii=False)
    assert ("S-04 Other line: Skipped: Limitation to run with data – please provide the required test data for testing "
            "(no &lt;line&gt; yet)") in card
    assert "<line>" not in card


def test_with_no_limits_the_card_has_no_extra_lines(tmp_path):
    svc, _, slack = run_for(tmp_path, plan_with([r for r in ROWS if "limit" not in r]))
    text = slack.updates[-1]["blocks"][0]["text"]["text"]
    assert "Skipped:" not in text and "Limitation" not in text
    assert text.splitlines()[0].startswith("Planned 4 scenarios")


def test_a_plan_that_runs_nothing_still_lists_its_limits(tmp_path):
    svc, gitlab, slack = run_for(tmp_path, plan_with([ROWS[3]], tests=()))
    card = slack.updates[-1]["text"]
    assert "0 automated, nothing ran" in card and "S-04 Other line: Skipped: Limitation to run with data" in card
    assert "no &lt;line&gt; yet" in card and len(gitlab.created) == 1


def test_a_long_plan_is_split_into_two_runs_on_one_thread(tmp_path):
    rows = [{"id": f"S-{n:02d}", "title": f"T{n}", "priority": "P1" if n < 4 else "P2"} for n in range(1, 13)]
    files = [f"tests/t{n}_live.py" for n in range(5)]
    svc, gitlab, slack = run_for(tmp_path, plan_with(rows + [dict(ROWS[0], test=f, id=f"C{i}", catalog_id="c")
                                                           for i, f in enumerate(files)], tests=files))
    first = svc.store.by_form(svc.channel, "reply.ts")
    second = [r for r in (svc.store.get(i) for i in (first.id + 1,)) if r][0]
    assert (first.ai_part, second.ai_part) == (1, 2)
    assert [r["id"] for r in first.ai_rows] == [f"S-{n:02d}" for n in range(1, 7)]
    assert [r["id"] for r in second.ai_rows] == [f"S-{n:02d}" for n in range(7, 13)]
    assert first.tests == tuple(files) and second.tests == ()
    assert first.reply_ts == second.reply_ts == "101.000001"
    variables = [c["variables"] for c in gitlab.created[1:]]
    assert variables[0]["QH_AI_PART"] == "1" and len(variables) == 1  # part 2 waits until part 1 finishes


def test_a_short_plan_is_not_split(tmp_path):
    svc, gitlab, _ = run_for(tmp_path, plan_with(ROWS))
    assert "QH_AI_PART" not in gitlab.created[-1]["variables"] and len(gitlab.created) == 2


def test_the_store_keeps_the_ai_rows_and_part(tmp_path):
    store = Store(tmp_path / "qh.sqlite")
    rows = ({"id": "S-02", "title": "Emoji", "priority": "P1"},)
    req = store.create("U1", "C1", "card.ts", None, canary_suite(), plan_job_id=7, ai_rows=rows, ai_part=2)
    again = store.get(req.id)
    assert again.ai_rows == rows and again.ai_part == 2
    plain = store.create("U1", "C1", "form.ts", None, canary_suite())
    assert plain.ai_rows == () and plain.ai_part is None


def test_the_runner_passes_the_part(tmp_path):
    gitlab = FakeGitLab()
    store = Store(tmp_path / "qh.sqlite")
    req = store.create("U1", "C1", "card.ts", None, canary_suite(), plan_job_id=7, ai_part=2)
    GitLabRunner(gitlab, canary_suite()).start(store.jobs(req.id)[0], req)
    assert gitlab.created[-1]["variables"]["QH_AI_PART"] == "2"
    plain = store.create("U1", "C1", "card2.ts", None, canary_suite(), plan_job_id=8)
    GitLabRunner(gitlab, canary_suite()).start(store.jobs(plain.id)[0], plain)
    assert "QH_AI_PART" not in gitlab.created[-1]["variables"]


def _reply(scenarios, total=2):
    from types import SimpleNamespace
    from ondemand.slack_ui import format_result
    req = Store(":memory:").create("U_ANA", "C1", "card.ts", None, canary_suite(), tests=("a",),
                                   plan_job_id=700, plan_ticket="K", plan_scenarios=17, not_run=("1", "2"))
    result = SimpleNamespace(status="failed", total=total, passed=1, failed=1, skipped=0, categories={},
                             reason=None, failures=[], duration_seconds=0, report_url=None, job_url=None,
                             by_test=True, scenarios=scenarios)
    return format_result(req, result)


def test_the_final_reply_counts_scenarios_when_ai_rows_ran():
    text = _reply({"total": 17, "passed": 14, "failed": 1, "skipped": 2})
    assert "*14 passed · 1 failed · 2 skipped* (of 17 scenarios)" in text
    assert "not run" not in text and "automated tests" not in text


def test_the_final_reply_without_ai_counts_is_as_before():
    text = _reply(None)
    assert "*1 passed · 1 failed · 0 skipped* (of 2 automated tests) · 2 not run" in text


def test_a_run_that_only_has_ai_rows_still_gets_the_scenario_line():
    assert "*3 passed · 0 failed · 0 skipped* (of 3 scenarios)" in _reply({"total": 3, "passed": 3, "failed": 0, "skipped": 0}, total=0)


def _poll_with_counts(tmp_path, counts, results=None, ai_rows=(), ai_part=None, part_one=None):
    import io
    import zipfile
    from test_live_page import NEW, OLD, LiveGitLab, live_service
    rid = NEW["run_id"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("history/index.json", json.dumps([OLD, NEW]))
        zf.writestr(f"history/{rid}/results.json", json.dumps(results or []))
        zf.writestr(f"history/{rid}/report/index.html", "<html></html>")
        if counts is not None:
            zf.writestr(f"history/{rid}/report/counts.json", json.dumps(counts))
    gitlab = LiveGitLab(index=[OLD, NEW], job_status="success", scripted=["success"])
    gitlab.archive = buf.getvalue()
    svc, gitlab, slack = live_service(tmp_path, gitlab)
    if part_one is not None:
        first = svc.store.create("U_ANA", "C1", "card0.ts", None, canary_suite(), thread_ts="101.1", plan_job_id=700, ai_part=1)
        job = svc.store.jobs(first.id)[0]
        svc.store.conn.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (job.id,))
        svc.store.complete(job.id, "passed", json.dumps({"scenarios": part_one}))
    svc.store.create("U_ANA", "C1", "card.ts", None, canary_suite(), thread_ts="101.1", tests=("tests/test_login_live.py",),
                     plan_job_id=700, plan_ticket="K", plan_scenarios=17, ai_rows=ai_rows, ai_part=ai_part)
    svc.dispatch()
    svc.poll()
    return svc, slack


def test_the_run_reads_the_scenario_counts_the_plan_page_wrote(tmp_path):
    svc, slack = _poll_with_counts(tmp_path, {"total": 17, "passed": 14, "failed": 1, "skipped": 2},
                                   results=[{"scenario_name": "a", "passed": True, "test_file": "tests/test_login_live.py"}])
    text = slack.replies[-1]["text"]
    assert "*14 passed · 1 failed · 2 skipped* (of 17 scenarios)" in text
    assert "Failed" in text.splitlines()[0]  # one failed scenario fails the run even if the catalog test passed


def test_a_run_with_no_counts_file_is_as_before(tmp_path):
    svc, slack = _poll_with_counts(tmp_path, None,
                                   results=[{"scenario_name": "a", "passed": True, "test_file": "tests/test_login_live.py"}])
    assert "(of 1 automated tests)" in slack.replies[-1]["text"] and "scenarios)" not in slack.replies[-1]["text"]


TESTS_RESULT = [{"scenario_name": "a", "passed": True, "test_file": "tests/test_login_live.py"}]


def test_when_part_two_finishes_one_combined_line_is_posted_after_its_own_reply(tmp_path):
    svc, slack = _poll_with_counts(tmp_path, {"total": 6, "passed": 5, "failed": 0, "skipped": 1}, TESTS_RESULT,
                                   ai_part=2, part_one={"total": 8, "passed": 6, "failed": 1, "skipped": 1})
    texts = [r["text"] for r in slack.replies]
    assert any("(of 6 scenarios)" in t for t in texts)
    assert texts[-1] == "<@U_ANA> *11 passed · 1 failed · 2 skipped* (of 14 scenarios, both parts)"


def test_a_single_run_or_part_one_posts_no_combined_line(tmp_path):
    svc, slack = _poll_with_counts(tmp_path, {"total": 6, "passed": 5, "failed": 0, "skipped": 1}, TESTS_RESULT)
    assert not any("both parts" in r["text"] for r in slack.replies)
    (tmp_path / "b").mkdir()
    svc, slack = _poll_with_counts(tmp_path / "b", {"total": 6, "passed": 5, "failed": 0, "skipped": 1}, TESTS_RESULT, ai_part=1)
    assert not any("both parts" in r["text"] for r in slack.replies)


def test_part_two_without_part_one_counts_posts_no_combined_line(tmp_path):
    svc, slack = _poll_with_counts(tmp_path, {"total": 6, "passed": 5, "failed": 0, "skipped": 1}, TESTS_RESULT, ai_part=2)
    assert not any("both parts" in r["text"] for r in slack.replies)


def test_a_catalog_only_plan_is_never_split_however_many_files(tmp_path):
    files = [f"tests/t{n}_live.py" for n in range(30)]
    rows = [dict(ROWS[0], test=f, id=f"C{i}", catalog_id="c") for i, f in enumerate(files)]
    svc, gitlab, _ = run_for(tmp_path, plan_with(rows, tests=files))
    req = svc.store.by_form(svc.channel, "reply.ts")
    assert req.ai_part is None and req.ai_rows == () and len(gitlab.created) == 2
    assert svc.store.part_one(req.thread_ts, req.plan_job_id) is None


def test_a_single_ai_row_is_not_split_into_a_second_empty_run(tmp_path):
    files = [f"tests/t{n}_live.py" for n in range(30)]
    rows = [dict(ROWS[0], test=f, id=f"C{i}", catalog_id="c") for i, f in enumerate(files)] + [ROWS[1]]
    svc, gitlab, _ = run_for(tmp_path, plan_with(rows, tests=files))
    req = svc.store.by_form(svc.channel, "reply.ts")
    assert req.ai_part is None and [r["id"] for r in req.ai_rows] == ["S-02"] and svc.store.part_one(req.thread_ts, req.plan_job_id) is None
