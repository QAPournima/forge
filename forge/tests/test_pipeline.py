"""Independent stage queues: one agent finishing a stage frees that agent at once."""

from ondemand.catalog import REVIEW_CHANNEL_ID
from ondemand.service import Service
from ondemand.store import Store

from test_canary_poc import FakeGitLab
from test_keyword import ChannelSlack
from test_missing_features import _start_spec


def test_mercury_picks_the_next_requirement_while_venus_plans_the_first(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_REQUIREMENTS_WORKERS", "1")
    monkeypatch.setenv("FORGE_PLANNING_WORKERS", "1")
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    svc.pipeline.drain_on_dispatch = False

    svc.begin_specify(REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": "501.0"}, "SPEC-13")
    first = slack.posts[-1]["blocks"][-1]["elements"][0]["value"]
    svc.begin_specify(REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": "502.0"}, "SPEC-14")
    second = slack.posts[-1]["blocks"][-1]["elements"][0]["value"]
    first_card = slack.posts[-2]["ts"]
    second_card = slack.posts[-1]["ts"]
    assert _start_spec(svc, slack, first, first_card, auto=True) is None
    first_tasks = {task["stage"]: task["status"] for task in svc.store.stage_tasks_for("specification", int(first))}
    assert first_tasks["requirements"] == "completed"
    assert first_tasks.get("planning") == "queued"
    assert svc.store.specification(int(second))["status"] == "choose"

    assert _start_spec(svc, slack, second, second_card, auto=True) is None
    first_tasks = {task["stage"]: task["status"] for task in svc.store.stage_tasks_for("specification", int(first))}
    second_tasks = {task["stage"]: task["status"] for task in svc.store.stage_tasks_for("specification", int(second))}
    assert first_tasks["planning"] == "completed"
    assert second_tasks["requirements"] == "completed"
    assert svc.store.specification(int(first))["status"] == "tickets"
    assert svc.store.specification(int(second))["prd_status"] == "APPROVED"


def test_approval_pauses_only_that_request(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_REQUIREMENTS_WORKERS", "1")
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    svc.begin_specify(REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": "601.0"}, "SPEC-12")
    first = slack.posts[-1]["blocks"][-1]["elements"][0]["value"]
    assert _start_spec(svc, slack, first, slack.posts[-1]["ts"]) is None
    assert svc.store.specification(int(first))["status"] == "WAITING_PRD_APPROVAL"
    waiting = [task for task in svc.store.stage_tasks_for("specification", int(first)) if task["stage"] == "requirements"]
    assert waiting and waiting[0]["status"] == "waiting"

    svc.begin_specify(REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": "602.0"}, "SPEC-13")
    second = slack.posts[-1]["blocks"][-1]["elements"][0]["value"]
    assert _start_spec(svc, slack, second, slack.posts[-1]["ts"]) is None
    assert svc.store.specification(int(second))["status"] == "WAITING_PRD_APPROVAL"


def test_failed_stage_retries_then_enters_intervention(tmp_path):
    store = Store(tmp_path / "qh.sqlite")
    slack = ChannelSlack()
    svc = Service(store, FakeGitLab(), slack)
    task = store.add_stage_task("specification", 9, "REQ-FAIL", "requirements")
    claimed = store.claim_stage_task("requirements", 1)
    svc.pipeline.fail(claimed, "temporary")
    again = store.stage_tasks_for("specification", 9)[0]
    assert again["status"] == "queued"
    assert again["retry_count"] == 1
    claimed = store.claim_stage_task("requirements", 1)
    svc.pipeline.fail(claimed, "temporary")
    claimed = store.claim_stage_task("requirements", 1)
    svc.pipeline.fail(claimed, "still failing")
    failed = store.stage_tasks_for("specification", 9)[0]
    assert failed["status"] == "failed"
    assert failed["retry_count"] == 3
    assert task["id"] == failed["id"]


def test_higher_priority_stage_task_is_claimed_first(tmp_path):
    store = Store(tmp_path / "qh.sqlite")
    low = store.add_stage_task("specification", 1, "REQ-LOW", "requirements", priority=0)
    high = store.add_stage_task("specification", 2, "REQ-HIGH", "requirements", priority=5)
    claimed = store.claim_stage_task("requirements", 1)
    assert claimed["id"] == high["id"]
    assert store.claim_stage_task("requirements", 1) is None
    store.update_stage_task(claimed["id"], status="completed")
    nxt = store.claim_stage_task("requirements", 1)
    assert nxt["id"] == low["id"]
