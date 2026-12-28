"""Local validate, saved AI tests, and the bug-to-fix hand-off."""

import json

from ondemand.app import handle_interaction
from ondemand.catalog import REVIEW_CHANNEL_ID, agent_limit, canary_suite
from ondemand.runners import LocalRunner
from ondemand.saved_tests import load_scenarios, record
from ondemand.service import Service
from ondemand.store import Store

from test_canary_poc import FakeGitLab
from test_keyword import ChannelSlack


def test_passing_ai_tests_are_saved_and_read_first(tmp_path):
    root = tmp_path / "saved"
    record(root, "storefront", [{"id": "1", "title": "Open the shop", "priority": "P1"}], passed=True)
    assert (root / "storefront" / "open-the-shop.json").is_file()
    runner = LocalRunner(str(tmp_path), str(tmp_path / "runs"), "http://127.0.0.1:8010", saved_dir=str(root))
    plan = runner.local_plan("QH-12 storefront web")
    titles = [row["title"] for row in plan["plan"]["scenarios"]]
    assert titles[0] == "Open the shop"
    assert titles[1] == "Check QH-12"
    assert plan["plan"]["triage"]["app"] == "storefront"


def test_a_failed_saved_test_is_replaced_and_a_new_failure_is_not_kept(tmp_path):
    root = tmp_path / "saved"
    record(root, "workspace", [{"id": "1", "title": "Open the shop", "priority": "P1"}], passed=True)
    replaced = record(root, "workspace", [{"id": "1", "title": "Open the shop", "priority": "P1"}], passed=False)
    fresh = record(root, "workspace", [{"id": "2", "title": "Brand new failure", "priority": "P1"}], passed=False)
    data = json.loads((root / "workspace" / "open-the-shop.json").read_text())
    assert replaced == 1 and data["status"] == "replaced" and "failed run" in data["body"]
    assert fresh == 0
    assert [row["title"] for row in load_scenarios(root, "workspace")] == ["Open the shop"]


def test_local_validate_plans_without_gitlab_and_queues_the_run(tmp_path):
    slack, gitlab = ChannelSlack(), FakeGitLab()
    runner = LocalRunner(str(tmp_path), str(tmp_path / "runs"), "http://127.0.0.1:8010", command=["/usr/bin/true"])
    svc = Service(Store(tmp_path / "qh.sqlite"), gitlab, slack, runner=runner)
    svc.watch_channel()
    svc._last_seen = "100.000000"
    slack.inbox.append({"ts": "101.000001", "user": "U_ANA", "text": "qualityhub validate QH-12 storefront web"})
    svc.watch_channel()
    assert gitlab.created == []
    form = slack.posts[-1]
    assert form["thread_ts"] == "101.000001"
    assert "Start the run" in str(form["blocks"])
    assert "Cancel" in str(form["blocks"])
    assert "Let the AI decide" in str(form["blocks"])
    assert "Mobile (Android app)" in str(form["blocks"])
    error = handle_interaction(svc, {
        "user": {"id": "U_ANA"},
        "channel": {"id": form["channel"]},
        "message": {"ts": form["ts"]},
        "actions": [{"action_id": "start_validate", "value": "start"}],
        "state": {"values": {
            "team": {"team": {"selected_option": {"value": "messaging"}}},
            "application": {"application": {"selected_option": {"value": "storefront"}}},
            "platforms": {"platforms": {"selected_options": [{"value": "web"}]}},
            "refs": {"refs": {"value": "QH-12"}},
            "test_data": {"test_data": {"value": ""}},
        }},
    }, lambda *_: {})
    assert error is None
    assert any("Jira project NOR" in reply["text"] for reply in slack.replies)
    request = svc.store.get_public("QH-1001")
    assert request.application == "storefront"
    assert request.team == "messaging"
    assert request.plan_ticket == "QH-12"
    assert any(row["title"] == "Check QH-12" for row in request.ai_rows)


def _failed_request(tmp_path):
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    request = svc.store.create(
        "U_ANA", REVIEW_CHANNEL_ID, "101.0", "http://thread", canary_suite(),
        plan_job_id=7, plan_ticket="QH-12",
        ai_rows=({"id": "1", "title": "Open the shop", "priority": "P1"},),
        application="storefront",
    )
    return svc, slack, request


def test_a_failed_validate_files_a_jira_bug_then_starts_the_fix(tmp_path):
    svc, slack, request = _failed_request(tmp_path)
    svc.offer_bug(request)
    assert "Found a likely product bug:" in str(slack.ephemerals[-1]["blocks"])
    assert "Create bug" in str(slack.ephemerals[-1]["blocks"])

    def click(action):
        return handle_interaction(svc, {
            "user": {"id": "U_ANA"},
            "channel": {"id": REVIEW_CHANNEL_ID},
            "message": {"ts": request.reply_ts},
            "actions": [{"action_id": action, "value": request.public_id}],
        }, lambda *_: {})

    assert click("create_jira_bug") is None
    assert "Filed <https://jira.example.com/browse/NOR-" in slack.replies[-1]["text"]
    assert "Start the fix" in str(slack.ephemerals[-1]["blocks"])
    assert click("start_fix") is None
    posted = "\n".join(reply["text"] for reply in slack.replies)
    assert "Findings (1/2)" in posted
    assert "*Inputs*" in posted
    assert "*QA THINKING*" in posted
    assert "*Plan*" in posted
    assert "*Findings (2/2):*" in posted
    assert "*Root cause*" in posted
    assert "*Verdict*" in posted
    assert "*Open questions*" in posted
    assert "Draft MR" not in posted
    assert "Approve findings" in str(slack.posts[-1]["blocks"])
    assert "Change" in str(slack.posts[-1]["blocks"])
    assert svc.store.bug(request.id)["status"] == "review_findings"

    assert click("review_yes") is None
    assert "Fix plan" in slack.replies[-1]["text"]
    assert "Approve fix" in str(slack.posts[-1]["blocks"])
    assert click("review_yes") is None
    assert "Draft MR" in slack.replies[-1]["text"]
    assert "Approve draft" in str(slack.posts[-1]["blocks"])
    assert click("review_yes") is None
    assert "Nothing is merged" in slack.replies[-1]["text"]
    assert "Run QualityHub validate" in str(slack.posts[-1]["blocks"])
    assert "Yes, run tests" in str(slack.posts[-1]["blocks"])
    assert svc.store.bug(request.id)["status"] == "offer_validate"
    assert click("validate_yes") is None
    assert "QA validation started" in slack.posts[-1]["text"]
    assert any("Planning the tests" in reply["text"] or "Matched tests" in reply["text"] for reply in slack.replies)
    assert svc.store.bug(request.id)["status"] == "validated"


def test_a_thread_reply_is_the_same_review_as_the_button():
    from ondemand.bugfix import parse_review

    assert parse_review("`approve`") == ("approve", "")
    assert parse_review("skip.") == ("skip", "")
    assert parse_review("`change:` check the cart") == ("change", "check the cart")
    assert parse_review("approve please") is None


def test_a_fix_step_waits_for_slack_review(tmp_path):
    svc, slack, request = _failed_request(tmp_path)
    svc.offer_bug(request, "2 of 7 checks failed")

    def click(action):
        return handle_interaction(svc, {
            "user": {"id": "U_ANA"},
            "channel": {"id": REVIEW_CHANNEL_ID},
            "message": {"ts": request.reply_ts},
            "actions": [{"action_id": action, "value": request.public_id}],
        }, lambda *_: {})

    click("create_jira_bug")
    click("start_fix")
    assert click("review_change") is None
    assert "Reply in this thread with the details" in slack.replies[-1]["text"]
    assert svc.store.bug(request.id)["status"] == "note_findings"
    slack.threads.append({"ts": "1900000000.000000", "user": "U_ANA", "text": "check the cart instead"})
    svc.read_reviews()
    assert "check the cart instead" in slack.replies[-1]["text"]
    assert svc.store.bug(request.id)["status"] == "review_findings"
    svc.stop_cdo_fix("U_ANA", "200.100000")
    assert svc.store.bug(request.id)["status"] == "stopped"
    assert "Developer task stopped" in slack.replies[-1]["text"]
    assert click("review_yes") is not None


def test_three_agents_run_and_the_fourth_starts_when_one_finishes(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_AGENT_LIMIT", "3")
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    for number, ticket in enumerate(("NOR-1042", "HAR-220", "LUM-318"), start=1):
        svc.begin_develop(REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": f"10{number}.0"}, ticket)
    assert len(svc.store.developments_awaiting()) == 3
    svc.begin_develop(REVIEW_CHANNEL_ID, {"user": "U_BEN", "ts": "104.0"}, "ATL-77")
    started = [row for row in svc.store.developments_awaiting() if row["ticket"] == "ATL-77"]
    assert started and started[0]["status"] == "plan" and started[0]["requester"] == "U_BEN"
    waiting = [task for task in svc.store.stage_tasks_for("development", started[0]["id"]) if task["stage"] == "development"]
    assert waiting and waiting[0]["status"] == "waiting"


def test_the_development_pool_defaults_to_two(tmp_path, monkeypatch):
    monkeypatch.delenv("FORGE_AGENT_LIMIT", raising=False)
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    svc.begin_develop(REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": "201.0"}, "NOR-1042")
    svc.begin_develop(REVIEW_CHANNEL_ID, {"user": "U_BEN", "ts": "202.0"}, "HAR-220")
    svc.begin_develop(REVIEW_CHANNEL_ID, {"user": "U_CIO", "ts": "203.0"}, "LUM-318")
    assert len(svc.store.developments_awaiting()) == 3
    assert all(row["status"] == "plan" for row in svc.store.developments_awaiting())


def test_agent_limit_defaults_to_two_and_never_passes_25(monkeypatch):
    monkeypatch.delenv("FORGE_AGENT_LIMIT", raising=False)
    assert agent_limit() == 2
    monkeypatch.setenv("FORGE_AGENT_LIMIT", "3")
    assert agent_limit() == 3
    monkeypatch.setenv("FORGE_AGENT_LIMIT", "100")
    assert agent_limit() == 25
    monkeypatch.setenv("FORGE_AGENT_LIMIT", "nope")
    assert agent_limit() == 2


def test_specify_turns_a_specification_into_qa(tmp_path):
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    svc.begin_specify(
        REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": "101.0"}, "Shoppers can leave before payment",
    )
    assert "Enable auto mode" in str(slack.posts[-1]["blocks"])
    spec_id = slack.posts[-1]["blocks"][-1]["elements"][0]["value"]
    assert _start_spec(svc, slack, spec_id) is None
    assert "orchestrates the engineering agents" in slack.replies[-2]["text"]
    assert "PRD agent" in slack.replies[-1]["text"]

    def click(action):
        return handle_interaction(svc, {
            "user": {"id": "U_ANA"},
            "channel": {"id": REVIEW_CHANNEL_ID},
            "message": {"ts": "101.0"},
            "actions": [{"action_id": action, "value": spec_id}],
        }, lambda *_: {})

    assert click("specify_yes") is None
    assert "Ticket agent" in slack.replies[-1]["text"]
    assert "SPEC-" in slack.replies[-1]["text"]
    assert click("specify_yes") is None
    assert "Code agent" in slack.replies[-1]["text"]
    assert "pull/" in slack.replies[-1]["text"]
    assert click("specify_yes") is None
    assert "Yes, run tests" in str(slack.posts[-1]["blocks"])
    assert click("specify_test") is None
    assert any("QA validation started" in post["text"] for post in slack.posts)
    assert svc.store.specification(int(spec_id))["status"] == "testing"


def test_the_extra_demo_specifications_resolve():
    from ondemand.specify import lookup
    expected = {
        "SPEC-13": "SHP-13",
        "SPEC-14": "SHP-14",
        "SPEC-15": "SHP-15",
        "SPEC-16": "SHP-16",
        "SPEC-17": "SHP-17",
        "SPEC-19": "SHP-19",
        "SPEC-20": "SHP-20",
    }
    for key, ticket in expected.items():
        found = lookup(key)
        assert found["key"] == key
        assert found["tickets"][0]["key"] == ticket
        assert found["pull_request"].startswith("https://github.com/example/shop/pull/")
        assert found["prd"]
    assert lookup("SPEC-18")["key"] == "SPEC-18"
    assert lookup("SPEC-1908") is None
    assert lookup("SPEC-18987") is None
    assert lookup("SPEC-1") is None
    assert lookup("qualityhub specify SPEC-1908") is None


def test_specify_reads_the_dummy_specification(tmp_path):
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    svc.begin_specify(REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": "301.0"}, "SPEC-12")
    spec_id = slack.posts[-1]["blocks"][-1]["elements"][0]["value"]
    assert _start_spec(svc, slack, spec_id) is None
    assert "SPEC-12" in slack.replies[-1]["text"]
    assert "Public shop visit on amazon.com" in slack.replies[-1]["text"]

    def click(action):
        return handle_interaction(svc, {
            "user": {"id": "U_ANA"},
            "channel": {"id": REVIEW_CHANNEL_ID},
            "message": {"ts": "301.0"},
            "actions": [{"action_id": action, "value": spec_id}],
        }, lambda *_: {})

    assert click("specify_yes") is None
    assert "NOR-1042" in slack.replies[-1]["text"]
    assert click("specify_yes") is None
    assert "pull/42" in slack.replies[-1]["text"]
    assert "SPEC-12" in slack.replies[-1]["text"]


def test_a_prd_waiting_for_approval_does_not_block_the_next_specification(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_AGENT_LIMIT", "1")
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    svc.begin_specify(REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": "201.0"}, "Leave before payment")
    first = slack.posts[-1]["blocks"][-1]["elements"][0]["value"]
    assert _start_spec(svc, slack, first, slack.posts[-1]["ts"]) is None
    assert svc.store.specification(int(first))["status"] == "WAITING_PRD_APPROVAL"
    svc.begin_specify(REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": "202.0"}, "A second specification")
    second = slack.posts[-1]["blocks"][-1]["elements"][0]["value"]
    assert _start_spec(svc, slack, second, slack.posts[-1]["ts"]) is None
    assert svc.store.specification(int(second))["status"] == "WAITING_PRD_APPROVAL"
    assert not any("queued at position" in reply["text"] for reply in slack.replies)


def test_auto_specifications_hand_qa_off_and_start_the_next_task(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_AGENT_LIMIT", "1")
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    ids = []
    for number, brief in enumerate(("SPEC-13", "SPEC-14", "SPEC-15", "SPEC-16"), start=1):
        svc.begin_specify(REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": f"30{number}.0"}, brief)
        spec_id = slack.posts[-1]["blocks"][-1]["elements"][0]["value"]
        assert _start_spec(svc, slack, spec_id, slack.posts[-1]["ts"], auto=True) is None
        ids.append(spec_id)
    assert [svc.store.specification(int(spec_id))["status"] for spec_id in ids] == [
        "testing", "testing", "testing", "testing",
    ]
    assert any("is with QA. The next queued task can start." in reply["text"] for reply in slack.replies)


def test_a_task_in_qa_does_not_block_the_next_queued_task(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_AGENT_LIMIT", "1")
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    held = svc.store.add_specification("U_ANA", REVIEW_CHANNEL_ID, "t-live", "SPEC-14", status="testing")
    svc.store.update_specification(held["id"], auto_mode="1")
    waiting = svc.store.add_specification("U_ANA", REVIEW_CHANNEL_ID, "t-next", "SPEC-16", status="queued")
    svc.store.update_specification(waiting["id"], auto_mode="1")
    svc._fill_agent_slot()
    assert svc.store.specification(held["id"])["status"] == "testing"
    assert svc.store.specification(waiting["id"])["status"] == "testing"
    assert any("An agent is free. Starting SPEC-16." in reply["text"] for reply in slack.replies)


def test_an_auto_spec_with_no_qa_run_frees_the_agent(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_AGENT_LIMIT", "3")
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    held = svc.store.add_specification("U_ANA", REVIEW_CHANNEL_ID, "t-held", "SPEC-13", status="auto")
    svc.store.update_specification(held["id"], auto_mode="1")
    waiting = svc.store.add_specification("U_ANA", REVIEW_CHANNEL_ID, "t-next", "SPEC-16", status="queued")
    svc.store.update_specification(waiting["id"], auto_mode="1")
    svc._release_idle_spec_agents()
    assert svc.store.specification(held["id"])["status"] == "finished"
    assert svc.store.specification(waiting["id"])["status"] == "testing"
    assert any("An agent is free. Starting SPEC-16." in reply["text"] for reply in slack.replies)


def test_a_testing_spec_with_a_live_run_keeps_its_agent(tmp_path):
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    row = svc.store.add_specification("U_ANA", REVIEW_CHANNEL_ID, "t-live", "SPEC-14", status="testing")
    svc.store.create(
        "U_ANA", REVIEW_CHANNEL_ID, "t-live", None, canary_suite(),
        team="messaging", thread_ts="t-live", plan_ticket="SHP-14",
    )
    svc._release_idle_spec_agents()
    assert svc.store.specification(row["id"])["status"] == "testing"


def test_a_failed_auto_start_lets_the_queued_spec_start(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_AGENT_LIMIT", "1")
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    calls = {"n": 0}

    def fail_until_stopped(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            waiting = svc.store.add_specification(
                "U_ANA", REVIEW_CHANNEL_ID, "t-next", "SPEC-16", status="queued",
            )
            svc.store.update_specification(waiting["id"], auto_mode="1")
        if calls["n"] <= 3:
            return "QA did not start."
        return None

    svc._queue_validation = fail_until_stopped
    svc.begin_specify(REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": "501.0"}, "SPEC-13")
    first = slack.posts[-1]["blocks"][-1]["elements"][0]["value"]
    assert _start_spec(svc, slack, first, auto=True) is None
    assert svc.store.specification(int(first))["status"] == "stopped"
    qa = [task for task in svc.store.stage_tasks_for("specification", int(first)) if task["stage"] == "qa"]
    assert qa and qa[0]["status"] == "failed"
    started = [row for row in (
        svc.store.specification_by_thread("t-next"),
    ) if row]
    assert started and started[0]["status"] == "testing"
    assert any("this agent is free" in reply["text"] for reply in slack.replies)


def test_a_failed_auto_run_frees_the_agent_when_the_retest_is_not_running(tmp_path):
    from types import SimpleNamespace
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    row = svc.store.add_specification("U_ANA", REVIEW_CHANNEL_ID, "t-fail", "SPEC-13", status="testing")
    svc.store.update_specification(row["id"], auto_mode="1")
    svc._release_spec_agent(SimpleNamespace(id=1, thread_ts="t-fail", auto_mode="1", status="failed"))
    assert svc.store.specification(row["id"])["status"] == "finished"


def test_auto_mode_runs_a_specification_without_approval(tmp_path):
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    svc.begin_specify(REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": "401.0"}, "SPEC-12")
    spec_id = slack.posts[-1]["blocks"][-1]["elements"][0]["value"]
    assert _start_spec(svc, slack, spec_id, auto=True) is None
    started = svc.store.specification(int(spec_id))
    assert started["status"] == "testing"
    assert started["prd_status"] == "APPROVED"
    text = " ".join(item["text"] for item in slack.replies)
    assert "Auto mode is on" in text
    assert "without waiting for approval" in text
    assert "NOR-1042" in text
    assert "pull/42" in text
    assert any("QA validation started" in post["text"] for post in slack.posts)


def test_auto_mode_records_each_agent_stage_before_qa(tmp_path):
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    svc.begin_specify(REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": "402.0"}, "SPEC-12")
    spec_id = slack.posts[-1]["blocks"][-1]["elements"][0]["value"]
    seen = []
    original = slack.reply

    def record_stage(channel, thread_ts, text, *args, **kwargs):
        seen.append(svc.store.specification(int(spec_id))["status"])
        return original(channel, thread_ts, text, *args, **kwargs)

    slack.reply = record_stage
    assert _start_spec(svc, slack, spec_id, auto=True) is None
    assert "auto" in seen
    assert "tickets" in seen
    assert "code" in seen
    stages = {task["stage"]: task["status"] for task in svc.store.stage_tasks_for("specification", int(spec_id))}
    assert stages["requirements"] == "completed"
    assert stages["planning"] == "completed"
    assert stages["development"] == "completed"
    assert stages["review"] == "completed"
    assert stages["qa"] == "running"
    assert svc.store.specification(int(spec_id))["status"] == "testing"
    assert svc.store.agents_busy(("auto",), ()) == 0


def test_auto_pipeline_still_holds_the_agent_until_qa(tmp_path):
    store = Store(tmp_path / "qh.sqlite")
    row = store.add_specification("U_ANA", REVIEW_CHANNEL_ID, "t-hold", "SPEC-12", status="tickets")
    store.update_specification(row["id"], auto_mode="1", prd_status="APPROVED")
    assert store.agents_busy(("auto",), ()) == 1
    store.update_specification(row["id"], status="testing")
    assert store.agents_busy(("auto",), ()) == 0


def test_a_failed_auto_run_fixes_once_then_stops(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "ondemand.bugfix.save_dummy_bug",
        lambda *_args, **_kwargs: "https://jira.example.com/browse/NOR-1001",
    )
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    request = svc.store.create(
        "U_ANA", REVIEW_CHANNEL_ID, "1.0", None, canary_suite(),
        team="messaging", plan_job_id=1, plan_ticket="NOR-1042", auto_mode="1",
    )

    class Failed:
        status = "failed"
        failures = [{"name": "cart total"}]

    svc._saved_and_bug(request, Failed())
    assert slack.ephemerals == []
    text = " ".join(item["text"] for item in slack.replies)
    assert "Auto mode learned" in text
    assert any("QA validation started" in post["text"] for post in slack.posts)
    retest = svc.store.create(
        "U_ANA", REVIEW_CHANNEL_ID, "2.0", None, canary_suite(),
        team="messaging", plan_job_id=2, plan_ticket="NOR-1042", auto_mode="retest",
    )
    svc.continue_auto(retest, "cart total")
    assert "Auto mode stopped after the retest" in slack.replies[-1]["text"]


def _start_spec(svc, slack, spec_id, message_ts=None, auto=False):
    selected = [{"value": "on"}] if auto else []
    return handle_interaction(svc, {
        "user": {"id": "U_ANA"},
        "channel": {"id": REVIEW_CHANNEL_ID},
        "message": {"ts": message_ts or slack.posts[-1]["ts"]},
        "actions": [{"action_id": "specify_start", "value": spec_id}],
        "state": {"values": {"auto_mode": {"auto_mode": {"selected_options": selected}}}},
    }, lambda *_: {})


def test_develop_first_opens_a_draft_then_starts_validation(tmp_path):
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    svc.begin_develop(REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": "101.0"}, "NOR-1042")
    assert "Fix first for NOR-1042" in slack.replies[-1]["text"]
    assert "Public shop visit on amazon.com" in slack.replies[-1]["text"]
    dev_id = str(svc.store.developments_awaiting()[0]["id"])

    def click(action):
        return handle_interaction(svc, {
            "user": {"id": "U_ANA"},
            "channel": {"id": REVIEW_CHANNEL_ID},
            "message": {"ts": "101.0"},
            "actions": [{"action_id": action, "value": dev_id}],
        }, lambda *_: {})

    assert click("develop_yes") is None
    assert "Change for NOR-1042" in slack.replies[-1]["text"]
    assert click("develop_yes") is None
    assert "pull/42" in str(slack.posts[-1]["blocks"])
    assert "Yes, run tests" in str(slack.posts[-1]["blocks"])
    assert click("develop_test") is None
    assert any("QA validation started" in post["text"] for post in slack.posts)
    assert svc.store.development(int(dev_id))["status"] == "testing"


def test_only_the_requester_can_answer_the_bug_offer(tmp_path):
    svc, _, request = _failed_request(tmp_path)
    svc.offer_bug(request)
    error = handle_interaction(svc, {
        "user": {"id": "U_BEN"},
        "channel": {"id": REVIEW_CHANNEL_ID},
        "message": {"ts": request.reply_ts},
        "actions": [{"action_id": "create_jira_bug", "value": request.public_id}],
    }, lambda *_: {})
    assert error.startswith("Only <@U_ANA>")


def test_the_catalog_match_runs_and_a_gap_is_ai_written(tmp_path):
    from ondemand.validate_plan import sketch

    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_login_live.py").write_text("def test_login():\n    assert True\n")
    catalog = repo / "catalog" / "scenarios.yaml"
    catalog.parent.mkdir()
    catalog.write_text(
        "scenarios:\n"
        "- id: login\n  app: storefront\n  title: Agent logs in\n  test: tests/test_login_live.py\n"
        "  tags: [login]\n  needs: []\n"
        "- id: empty\n  app: storefront\n  title: Empty login needs records\n  test: tests/missing.py\n"
        "  tags: [login]\n  needs: [account]\n"
    )
    result = sketch("Check login QH-12", "messaging", "storefront", None, catalog)
    assert result["tests"] == ["tests/test_login_live.py"]
    titles = [row["title"] for row in result["plan"]["scenarios"]]
    assert "Agent logs in" in titles
    assert "Check QH-12" in titles
    skipped = [row for row in result["plan"]["scenarios"] if row.get("limit")]
    assert skipped and skipped[0]["limit"]["kind"] == "data"


def test_the_dummy_amazon_ticket_and_mr_select_the_shop_test(monkeypatch):
    from ondemand.validate_plan import sketch

    monkeypatch.setenv("JIRA_API_TOKEN", "dummy-jira-token")
    monkeypatch.setenv("GITHUB_TOKEN", "dummy-github-token")
    ticket = sketch("NOR-1042", "messaging", "storefront", None)
    pull = sketch("https://github.com/example/shop/pull/42", "messaging", "amazon", None)
    assert ticket["ticket"] == "NOR-1042"
    assert ticket["sources"]["ticket"]["url"] == "https://jira.example.com/browse/NOR-1042"
    assert ticket["sources"]["pull_request"]["number"] == 42
    assert ticket["tests"] == ["tests/test_amazon_shop_live.py"]
    assert pull["ticket"] == "NOR-1042"
    assert pull["tests"] == ["tests/test_amazon_shop_live.py"]
    for key in ("HAR-220", "LUM-318", "ATL-77"):
        other = sketch(key, "messaging", "storefront", None)
        assert other["ticket"] == key
        assert other["tests"] == ["tests/test_amazon_shop_live.py"]
        assert other["sources"]["pull_request"]["url"].startswith("https://github.com/example/shop/pull/")
    assert pull["plan"]["triage"]["app"] == "amazon"

    monkeypatch.setenv("JIRA_API_TOKEN", "real-token")
    monkeypatch.setenv("GITHUB_TOKEN", "real-token")
    monkeypatch.setenv("JIRA_BASE_URL", "https://jira.example.com")
    blocked = sketch("NOR-1042", "messaging", "storefront", None)
    assert blocked["sources"] == {}
    assert blocked["tests"] == []

    monkeypatch.setenv("QH_TRACKER", "mtm")
    monkeypatch.setenv("QH_GIT", "gitlab")
    other = sketch("TC#1042", "messaging", "storefront", None)
    assert other["sources"] == {}


def test_a_team_without_jira_is_offered_fix_it(tmp_path):
    svc, slack, request = _failed_request(tmp_path)
    request.team = "other"
    svc.offer_bug(request)
    assert "Fix it" in str(slack.ephemerals[-1]["blocks"])
    assert "Create Jira bug" not in str(slack.ephemerals[-1]["blocks"])
