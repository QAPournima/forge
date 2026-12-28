"""IDE command line uses the same workflow as Slack and does not post to Slack."""

from pathlib import Path

from fastapi.testclient import TestClient

from ondemand.app import create_app
from ondemand.chat_router import ChatRouter
from ondemand.ide import ide_allowed, run_ide_command
from ondemand.ide_chat import IDE_CHANNEL, IdeChat
from ondemand.runners import LocalRunner
from ondemand.service import Service
from ondemand.store import Store

from test_canary_poc import FakeGitLab
from test_keyword import ChannelSlack

ROOT = Path(__file__).resolve().parents[1]


def _service(tmp_path, runner=None):
    slack = ChannelSlack()
    store = Store(tmp_path / "qh.sqlite")
    service = Service(store, FakeGitLab(), ChatRouter(slack, IdeChat(store)), runner=runner)
    return service, slack


def _client(service):
    return TestClient(create_app(service, signing_secret="s"))


def test_plain_text_does_not_start_specify(tmp_path):
    service, slack = _service(tmp_path)
    result = run_ide_command(service, "still no side bar", "ide-ana")
    assert result["ok"] is False
    assert "qualityhub specify" in (result.get("text") or "")
    row = service.store.conn.execute(
        "SELECT id FROM specifications WHERE requester = 'ide-ana'"
    ).fetchone()
    assert row is None
    assert slack.posts == []


def test_typed_requirement_starts_specify_with_that_brief(tmp_path):
    service, slack = _service(tmp_path)
    started = run_ide_command(service, "specify test the 123", "ide-ana")
    assert started["ok"] is True
    row = service.store.conn.execute(
        "SELECT brief, status FROM specifications WHERE requester = 'ide-ana'"
    ).fetchone()
    assert row["brief"] == "test the 123"
    assert row["status"] == "choose"
    assert "Say qualityhub" not in (started.get("text") or "")
    assert slack.posts == []


def test_ide_specify_stays_off_slack(tmp_path):
    service, slack = _service(tmp_path)
    client = _client(service)
    started = client.post("/api/ide/command", json={"text": "qualityhub specify SPEC-12", "user": "ide-ana"})
    assert started.status_code == 200
    body = started.json()
    assert body["ok"] is True
    row = service.store.conn.execute(
        "SELECT brief, status, slack_channel FROM specifications WHERE requester = 'ide-ana'"
    ).fetchone()
    assert row["brief"] == "SPEC-12"
    assert row["status"] == "choose"
    assert row["slack_channel"] == IDE_CHANNEL
    assert slack.posts == []
    assert slack.replies == []


def test_start_auto_without_a_space_starts_the_specification(tmp_path):
    service, slack = _service(tmp_path)
    assert run_ide_command(service, "specify SPEC-12", "ide-ana")["ok"] is True
    started = run_ide_command(service, "qualityhub start--auto", "ide-ana")
    assert started["ok"] is True
    row = service.store.conn.execute(
        "SELECT status, auto_mode FROM specifications WHERE requester = 'ide-ana'"
    ).fetchone()
    assert row["status"] == "testing"
    assert row["auto_mode"] == "1"
    assert "Say qualityhub" not in (started.get("text") or "")
    assert slack.posts == []
    texts = [item["text"] for item in started.get("messages") or []]
    assert any("without waiting for approval" in text for text in texts)
    assert not any("waits for a person to approve" in text for text in texts)


def test_review_message_shows_the_specification_link(tmp_path):
    service, slack = _service(tmp_path)
    service.public_url = "http://127.0.0.1:8010"
    assert run_ide_command(service, "specify SPEC-12", "ide-ana")["ok"] is True
    started = run_ide_command(service, "start", "ide-ana")
    assert started["ok"] is True
    row = service.store.conn.execute(
        "SELECT id FROM specifications WHERE requester = 'ide-ana'"
    ).fetchone()
    link = f"http://127.0.0.1:8010/prd/QH-{row['id']}"
    texts = [item["text"] for item in started.get("messages") or []]
    assert f"Review this step. Specification: {link}" in texts
    assert slack.posts == []


def test_ide_start_and_approve_follow_the_slack_specify_flow(tmp_path):
    service, slack = _service(tmp_path)
    assert run_ide_command(service, "specify SPEC-12", "ide-ana")["ok"] is True
    started = run_ide_command(service, "start", "ide-ana")
    assert started["ok"] is True
    row = service.store.conn.execute(
        "SELECT id, status FROM specifications WHERE requester = 'ide-ana'"
    ).fetchone()
    assert row["status"] == "WAITING_PRD_APPROVAL"
    review = [item["text"] for item in started.get("messages") or []]
    assert any(line.startswith("Review this step") for line in review)
    approved = run_ide_command(service, "approve", "ide-ana")
    assert approved["ok"] is True
    row = service.store.specification(row["id"])
    assert row["status"] == "tickets"
    skipped = run_ide_command(service, "skip", "ide-ana")
    assert skipped["ok"] is True
    assert service.store.specification(row["id"])["status"] == "skipped"
    assert slack.posts == []


def test_ide_develop_validate_support_and_form_use_the_same_sentences(tmp_path):
    runner = LocalRunner(str(tmp_path), str(tmp_path / "runs"), "http://127.0.0.1:8010", command=["/usr/bin/true"])
    service, slack = _service(tmp_path, runner=runner)
    assert run_ide_command(service, "qualityhub develop NOR-1042", "ide-ana")["ok"] is True
    development = service.store.conn.execute(
        "SELECT ticket, status, slack_channel FROM developments WHERE requester = 'ide-ana'"
    ).fetchone()
    assert development["ticket"] == "NOR-1042"
    assert development["status"] == "plan"
    assert development["slack_channel"] == IDE_CHANNEL
    assert run_ide_command(service, "qualityhub validate NOR-1042", "ide-ben")["ok"] is True
    form = service.store.conn.execute(
        "SELECT source_text, slack_channel FROM validate_forms WHERE requester = 'ide-ben'"
    ).fetchone()
    assert "NOR-1042" in form["source_text"]
    assert form["slack_channel"] == IDE_CHANNEL
    support = run_ide_command(
        service,
        "qualityhub support The cart total stayed at zero after adding a lamp.",
        "ide-cat",
    )
    assert support["ok"] is True
    case = service.store.conn.execute(
        "SELECT status, slack_channel FROM support_cases WHERE requester = 'ide-cat'"
    ).fetchone()
    assert case["slack_channel"] == IDE_CHANNEL
    assert case["status"] in {"reproduced", "not_reproduced", "needs_details"}
    assert run_ide_command(service, "qualityhub", "ide-dan")["ok"] is True
    opened = service.store.conn.execute(
        "SELECT slack_channel FROM forms WHERE requester = 'ide-dan'"
    ).fetchone()
    assert opened["slack_channel"] == IDE_CHANNEL
    assert slack.posts == []
    assert slack.replies == []


def test_ide_api_requires_the_token_when_one_is_set(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_IDE_TOKEN", "local-ide-token")
    service, _slack = _service(tmp_path)
    client = _client(service)
    denied = client.post("/api/ide/command", json={"text": "status", "user": "ide-ana"})
    assert denied.status_code == 403
    allowed = client.post(
        "/api/ide/command",
        json={"text": "status", "user": "ide-ana"},
        headers={"X-Forge-Ide-Token": "local-ide-token"},
    )
    assert allowed.status_code == 200
    assert ide_allowed("8.8.8.8") is False
    assert ide_allowed("127.0.0.1") is False


def test_command_reply_does_not_replay_older_thread_text(tmp_path):
    service, _slack = _service(tmp_path)
    chat = IdeChat(service.store)
    chat.post_message(IDE_CHANNEL, "Please configure your test execution.", None)
    chat.post_message(IDE_CHANNEL, "QH-1033 was already requested", None)
    result = run_ide_command(service, "still run", "ide-ana")
    texts = [row.get("text") or "" for row in result.get("messages") or []]
    assert result["ok"] is False
    assert "Please configure your test execution." not in texts
    assert "QH-1033 was already requested" not in texts
    assert "qualityhub specify" in (result.get("text") or "")


def test_qualityhub_opens_a_form_while_a_request_is_running(tmp_path):
    from ondemand.catalog import canary_suite

    service, slack = _service(tmp_path)
    request = service.store.create("ide-ana", "IDE", "run.ts", None, canary_suite())
    service.store.conn.execute("UPDATE requests SET status = 'running' WHERE id = ?", (request.id,))
    service.store.conn.commit()
    result = run_ide_command(service, "qualityhub", "ide-ana")
    texts = " ".join([result.get("text") or ""] + [row.get("text") or "" for row in result.get("messages") or []])
    assert result["ok"] is True
    assert "Please configure your test execution." in texts
    assert f"{request.public_id} is running" not in texts
    assert slack.posts == []


def test_progress_returns_later_lines_and_running_status(tmp_path):
    from ondemand.catalog import canary_suite
    from ondemand.ide import ide_progress, plain_chat

    service, _slack = _service(tmp_path)
    chat = IdeChat(service.store)
    before = chat.latest_id()
    chat.reply(IDE_CHANNEL, "1.0", "<@ide-user> Execution started for QH-2001. <http://127.0.0.1:8010/r/QH-2001|Live progress>")
    request = service.store.create("ide-ana", "IDE", "progress.ts", None, canary_suite())
    service.store.conn.execute("UPDATE requests SET status = 'running' WHERE id = ?", (request.id,))
    service.store.conn.commit()
    service._progress = {}
    progress = ide_progress(service, before)
    texts = [row["text"] for row in progress["messages"]]
    assert any("Execution started for QH-2001" in text for text in texts)
    assert progress["active"][0]["public_id"] == request.public_id
    assert progress["active"][0]["status"] == "running"
    assert request.public_id in progress["line"]
    assert "running" in progress["line"]
    job = service.store.conn.execute("SELECT id FROM jobs WHERE request_id = ?", (request.id,)).fetchone()
    run = tmp_path / "runs" / str(job["id"])
    run.mkdir(parents=True)
    (run / "tests.txt").write_text("tests/test_amazon_shop_live.py\n")
    (run / "pytest.log").write_text(
        "tests/test_amazon_shop_live.py::test_open_the_store_and_explore_the_home_page PASSED [ 14%]\n"
        "tests/test_amazon_shop_live.py::test_search_for_headphones\n"
    )
    service.runner = LocalRunner(str(tmp_path), str(tmp_path / "runs"), "http://test")
    live = ide_progress(service, before)
    assert "Search for headphones" in live["line"]
    assert "1 passed" in live["line"]
    started = plain_chat(texts[0])
    assert started == "Tests started for QH-2001. Follow live progress: http://127.0.0.1:8010/r/QH-2001"
    assert "<@" not in started
    assert plain_chat("QH-1039 has finished: :red_circle: Failed") == "QH-1039 finished. The checks failed."
    assert plain_chat("*2 passed · 4 failed · 1 skipped* (of 7 results)") == "2 passed, 4 failed, 1 skipped, of 7 checks."
    client = _client(service)
    posted = client.post("/api/ide/progress", json={"after_id": before})
    assert posted.status_code == 200
    assert posted.json()["latest_id"] >= progress["latest_id"]


def test_windows_and_mac_launchers_are_present():
    mac = (ROOT / "bin" / "qualityhub").read_text()
    windows = (ROOT / "bin" / "qualityhub.cmd").read_text()
    assert "ondemand.ide_cli" in mac
    assert "ondemand.ide_cli" in windows
    assert "python3" in mac
    assert "python" in windows
    assert "FORGE_PYTHON" in mac
    assert "FORGE_PYTHON" in windows
    tasks = (ROOT / ".vscode" / "tasks.json").read_text()
    assert "qualityhub.cmd" in tasks
    assert "bin/qualityhub" in tasks
