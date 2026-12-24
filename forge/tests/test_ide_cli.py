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


def test_ide_start_and_approve_follow_the_slack_specify_flow(tmp_path):
    service, slack = _service(tmp_path)
    assert run_ide_command(service, "specify SPEC-12", "ide-ana")["ok"] is True
    started = run_ide_command(service, "start", "ide-ana")
    assert started["ok"] is True
    row = service.store.conn.execute(
        "SELECT id, status FROM specifications WHERE requester = 'ide-ana'"
    ).fetchone()
    assert row["status"] == "WAITING_PRD_APPROVAL"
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
