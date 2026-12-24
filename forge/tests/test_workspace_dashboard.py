"""Workspace Dashboard: shared sign-in, stored work counts, and project scope."""

from types import SimpleNamespace

from fastapi.testclient import TestClient

from ondemand.admin import bootstrap_admin
from ondemand.app import create_app
from ondemand.catalog import canary_suite
from ondemand.store import Store


def _client(tmp_path, email="admin@example.com", password="correct-horse"):
    store = Store(tmp_path / "ondemand.sqlite")
    bootstrap_admin(store, email=email, password=password)
    service = SimpleNamespace(store=store, reports_dir=None, runner=None, public_url="http://test")
    return TestClient(create_app(service, signing_secret="s")), store


def _add_request(store, public_id, status, workspace_id=None, project_id=None):
    org_id = store.conn.execute("SELECT id FROM organisations WHERE slug = 'default'").fetchone()["id"]
    if workspace_id is None:
        workspace_id = store.conn.execute(
            "SELECT id FROM workspaces WHERE organisation_id = ? AND slug = 'default'", (org_id,)
        ).fetchone()["id"]
    store.conn.execute(
        """INSERT INTO requests (
            public_id, requester, status, team, application, platforms, areas,
            environment, test_type, slack_channel, form_message_ts, created_at,
            organisation_id, workspace_id, project_id
        ) VALUES (?, 'U1', ?, 'shop', 'web', '[]', '[]', 'staging', 'full', 'C1', ?,
                  '2026-12-01T00:00:00+00:00', ?, ?, ?)""",
        (public_id, status, public_id, org_id, workspace_id, project_id),
    )
    store.conn.commit()
    return org_id, workspace_id


def test_workspace_requires_sign_in(tmp_path):
    client, _store = _client(tmp_path)
    denied = client.get("/api/workspace/overview")
    assert denied.status_code == 401
    page = client.get("/workspace")
    assert page.status_code == 200
    assert "Sign in" in page.text
    assert "/workspace" in page.text


def test_workspace_overview_uses_stored_request_status(tmp_path):
    client, store = _client(tmp_path)
    _add_request(store, "QH-2001", "failed")
    _add_request(store, "QH-2002", "queued")
    _add_request(store, "QH-2003", "passed")
    client.post("/api/admin/session", json={"email": "admin@example.com", "password": "correct-horse"})
    overview = client.get("/api/workspace/overview")
    assert overview.status_code == 200
    body = overview.json()
    assert body["kpis"]["total_requests"] == 3
    assert body["kpis"]["failed"] == 1
    assert body["kpis"]["in_progress"] == 1
    assert body["kpis"]["completed"] == 1
    assert body["pipeline"][0]["count"] == 3
    assert body["pipeline"][-1]["count"] == 1
    assert body["pipeline"][0]["progress"] == 33
    assert body["pipeline"][0]["blocked"] == 1
    assert body["kpi_links"]["failed"] == "/workspace/requests?status=failed"
    assert body["kpi_links"]["awaiting_approval"] == "/workspace/approvals"
    assert body["answers"]["blocked_requests"] == 1
    assert body["answers"]["delivered"] == 1
    assert body["answers"]["delivery_rate"] == 33
    assert body["kpi_charts"]["labels"] == ["2026-12-01"]
    assert body["kpi_charts"]["sparklines"]["total_requests"] == [3]
    assert body["kpi_charts"]["sparklines"]["failed"] == [1]
    assert body["kpi_charts"]["sparklines"]["completed"] == [1]
    assert body["kpi_charts"]["volume"]["created"] == [3]
    assert body["kpi_charts"]["volume"]["finished"] == [1]
    assert {row["label"]: row["value"] for row in body["kpi_charts"]["status_mix"]}["Failed"] == 1
    assert "needs_attention" in body
    assert body["agents"][0]["completed"] >= 0
    assert body["agents"][0]["display_name"] == "Mercury"
    assert body["agents"][0]["planet_name"] == "Mercury"
    assert body["agent_pipeline"]["active_count"] == 0
    assert body["agents"][2]["current_task"]["title"] == "No current task"
    assert any("Jupiter" in line for line in body["agent_pipeline"]["output"])
    failed = client.get("/api/workspace/records?kind=requests&status=failed")
    assert {row["public_id"] for row in failed.json()["rows"]} == {"QH-2001"}
    page = client.get("/workspace")
    assert page.status_code == 200
    assert "Dashboard" in page.text
    assert ">Overview<" not in page.text
    assert "Work pipeline" not in page.text
    assert "Recent workspace activity" not in page.text
    assert "Needs attention" not in page.text
    assert "Project health" not in page.text
    assert "Live task" in page.text
    assert "Which projects are progressing?" in page.text
    assert "What has actually been delivered?" in page.text
    assert "Key KPI" in page.text
    assert "sparkline" in page.text
    assert "Requests over time" in page.text
    assert "Agent work pipeline" not in page.text
    assert "Agent orchestration" in page.text
    assert "Human approval queue" not in page.text
    assert "Admin Control Centre" in page.text
    admin = client.get("/admin")
    assert "Home" in admin.text
    requests = client.get("/api/workspace/records?kind=requests")
    assert requests.status_code == 200
    assert {row["public_id"] for row in requests.json()["rows"]} == {"QH-2001", "QH-2002", "QH-2003"}
    assert "Quality Center" in page.text
    assert "Workspace Members" not in page.text
    assert "Bugs & Support Cases" not in page.text


def test_project_filter_does_not_count_unlinked_work(tmp_path):
    client, store = _client(tmp_path)
    org_id, workspace_id = _add_request(store, "QH-2004", "failed")
    store.conn.execute(
        """INSERT INTO projects (organisation_id, workspace_id, slug, name, created_at, status)
           VALUES (?, ?, 'sales', 'Sales', '2026-12-01T00:00:00+00:00', 'active')""",
        (org_id, workspace_id),
    )
    store.conn.commit()
    project_id = store.conn.execute("SELECT id FROM projects WHERE slug = 'sales'").fetchone()["id"]
    client.post("/api/admin/session", json={"email": "admin@example.com", "password": "correct-horse"})
    workspace = client.get(f"/api/workspace/overview?workspace_id={workspace_id}").json()
    project = client.get(f"/api/workspace/overview?project_id={project_id}").json()
    assert workspace["kpis"]["total_requests"] == 1
    assert project["kpis"]["total_requests"] == 0
    assert project["project_health"][0]["overdue"] is None
    assert workspace["project_health"][0]["progress"] is None


def test_workspace_pages_are_available_after_sign_in(tmp_path):
    client, _store = _client(tmp_path)
    client.post("/api/admin/session", json={"email": "admin@example.com", "password": "correct-horse"})
    for path in (
        "/workspace/projects",
        "/workspace/requests",
        "/workspace/specifications",
        "/workspace/jobs",
        "/workspace/development",
        "/workspace/agents",
        "/workspace/qa",
        "/workspace/approvals",
        "/workspace/reports",
        "/workspace/settings",
    ):
        page = client.get(path)
        assert page.status_code == 200
        assert "FORGE Workspace" in page.text
    projects = client.get("/workspace/projects")
    assert "Project health" in projects.text
    agents = client.get("/workspace/agents")
    assert "Agent orchestration" in agents.text
    assert "Work pipeline" in agents.text
    assert "Agent work pipeline" in agents.text
    assert "Requirements → Planning → Development → Review → QA → Reporting" not in agents.text
    assert "Activity" in agents.text
    assert "Output" in agents.text
    quality = client.get("/workspace/qa")
    assert "Quality Center" in quality.text
    assert "Support cases" in quality.text
    bugs = client.get("/workspace/bugs", follow_redirects=False)
    assert bugs.status_code == 302
    assert bugs.headers["location"] == "/workspace/qa?tab=bugs"
    members = client.get("/workspace/members")
    assert members.status_code == 404


def test_workspace_records_paginate_fifteen_rows(tmp_path):
    client, store = _client(tmp_path)
    for index in range(16):
        _add_request(store, f"QH-21{index:02d}", "failed")
    client.post("/api/admin/session", json={"email": "admin@example.com", "password": "correct-horse"})
    first = client.get("/api/workspace/records?kind=requests&page=1&page_size=15").json()
    second = client.get("/api/workspace/records?kind=requests&page=2&page_size=15").json()
    assert first["total"] == 16
    assert first["pages"] == 2
    assert len(first["rows"]) == 15
    assert len(second["rows"]) == 1
    page = client.get("/workspace/requests")
    assert "Previous page" in page.text
    assert "Last page" in page.text
    assert "page_size', '15'" in page.text


def test_custom_agent_name_replaces_planet_default(tmp_path):
    client, _store = _client(tmp_path)
    client.post("/api/admin/session", json={"email": "admin@example.com", "password": "correct-horse"})
    denied = client.put("/api/workspace/agent-names", json={"names": {"qa": "Bad@Name"}})
    assert denied.status_code == 400
    saved = client.put("/api/workspace/agent-names", json={"names": {"qa": "Atlas"}})
    assert saved.status_code == 200
    names = {row["agent_key"]: row for row in saved.json()["names"]}
    assert names["qa"]["display_name"] == "Atlas"
    assert names["qa"]["planet_name"] == "Jupiter"
    overview = client.get("/api/workspace/overview").json()
    qa = next(agent for agent in overview["agents"] if agent["agent_key"] == "qa")
    assert qa["display_name"] == "Atlas"
    reset = client.put("/api/workspace/agent-names", json={"names": {"qa": ""}})
    assert reset.json()["names"][4]["display_name"] == "Jupiter"
    settings = client.get("/workspace/settings")
    assert "Agent names" in settings.text
    assert "Save agent names" in settings.text


def test_specification_jira_id_can_be_linked(tmp_path):
    client, store = _client(tmp_path)
    org_id = store.conn.execute("SELECT id FROM organisations WHERE slug = 'default'").fetchone()["id"]
    workspace_id = store.conn.execute(
        "SELECT id FROM workspaces WHERE organisation_id = ? AND slug = 'default'", (org_id,)
    ).fetchone()["id"]
    store.conn.execute(
        """INSERT INTO specifications (
            requester, slack_channel, thread_ts, brief, status, created_at,
            organisation_id, workspace_id
        ) VALUES ('U1', 'C1', '1.1', 'SPEC-12', 'WAITING_PRD_APPROVAL',
                  '2026-12-01T00:00:00+00:00', ?, ?)""",
        (org_id, workspace_id),
    )
    store.conn.commit()
    spec_id = store.conn.execute("SELECT id FROM specifications WHERE brief = 'SPEC-12'").fetchone()["id"]
    denied = client.put(f"/api/workspace/specifications/{spec_id}/jira", json={"jira_id": "SHP-13"})
    assert denied.status_code == 401
    client.post("/api/admin/session", json={"email": "admin@example.com", "password": "correct-horse"})
    bad = client.put(f"/api/workspace/specifications/{spec_id}/jira", json={"jira_id": "SPEC-12"})
    assert bad.status_code == 400
    saved = client.put(f"/api/workspace/specifications/{spec_id}/jira", json={"jira_id": "shp-13"})
    assert saved.status_code == 200
    assert saved.json()["jira_id"] == "SHP-13"
    rows = client.get("/api/workspace/records?kind=specifications").json()["rows"]
    assert rows[0]["jira_id"] == "SHP-13"
    page = client.get("/workspace/specifications")
    assert "Jira ID" in page.text
    assert "Link" in page.text
    assert "Start" in page.text
    assert "Completed" in page.text
    assert "Versions" in page.text
    assert "History" in page.text


def test_specification_history_tree_uses_stored_versions(tmp_path):
    client, store = _client(tmp_path)
    org_id = store.conn.execute("SELECT id FROM organisations WHERE slug = 'default'").fetchone()["id"]
    workspace_id = store.conn.execute(
        "SELECT id FROM workspaces WHERE organisation_id = ? AND slug = 'default'", (org_id,)
    ).fetchone()["id"]
    store.conn.execute(
        """INSERT INTO specifications (
            requester, slack_channel, thread_ts, brief, status, created_at,
            organisation_id, workspace_id, confluence_page_id, confluence_version, prd_status
        ) VALUES ('U-author', 'C1', '1.1', 'SPEC-12', 'finished',
                  '2026-12-01T00:00:00+00:00', ?, ?, 'QH-12', '2', 'APPROVED')""",
        (org_id, workspace_id),
    )
    store.conn.commit()
    spec_id = store.conn.execute("SELECT id FROM specifications WHERE brief = 'SPEC-12'").fetchone()["id"]
    state = tmp_path / "state" / "confluence"
    (state / "versions" / "QH-12").mkdir(parents=True)
    (state / "versions" / "QH-12" / "v1.md").write_text(
        "<!-- forge-version:1 -->\n| **Status** | `DRAFT` |\n| **Requester** | U-author |\n| **Approved By** | — |\n"
    )
    (state / "QH-12.md").write_text(
        "<!-- forge-version:2 -->\n| **Status** | `APPROVED` |\n| **Requester** | U-author |\n"
        "| **Approved By** | auto |\n### Change\nKeep the cart total visible.\n"
    )
    store.save_specification_revision(
        spec_id, 2, status="APPROVED", requested_by="U-author",
        change_note="Keep the cart total visible.", approved_by="auto",
        created_at="2026-12-02T00:00:00+00:00",
    )
    client.post("/api/admin/session", json={"email": "admin@example.com", "password": "correct-horse"})
    rows = client.get("/api/workspace/records?kind=specifications").json()["rows"]
    assert rows[0]["started_at"] == "2026-12-01T00:00:00+00:00"
    assert rows[0]["version_count"] == 2
    assert rows[0]["approver"] == "auto"
    assert rows[0]["author_differs"] is True
    history = client.get(f"/api/workspace/specifications/{spec_id}").json()
    assert history["version_count"] == 2
    assert history["history"][1]["change_note"] == "Keep the cart total visible."
    assert history["history"][1]["proposed_fix"] == "Updated the PRD with this change: Keep the cart total visible."
    assert history["history"][1]["requested_by"] == "U-author"
    assert history["approver"] == "auto"
    assert history["author_differs"] is True
    page = client.get("/workspace/specifications")
    assert "Proposed fix" in page.text
    assert "details and revision history" in page.text


def test_jobs_show_linked_specification_jira_and_mr(tmp_path):
    client, store = _client(tmp_path)
    org_id, workspace_id = _add_request(store, "QH-2008", "failed")
    store.conn.execute(
        "UPDATE requests SET thread_ts = '9.9', slack_channel = 'C1', plan_ticket = 'SHP-13' WHERE public_id = 'QH-2008'"
    )
    request_id = store.conn.execute("SELECT id FROM requests WHERE public_id = 'QH-2008'").fetchone()["id"]
    store.conn.execute(
        """INSERT INTO specifications (
            requester, slack_channel, thread_ts, brief, status, created_at, mr_url,
            organisation_id, workspace_id, confluence_page_id
        ) VALUES ('U1', 'C1', '9.9', 'SPEC-18', 'finished', '2026-12-01T00:00:00+00:00',
                  'https://github.com/example/shop/pull/43', ?, ?, 'QH-24')""",
        (org_id, workspace_id),
    )
    store.conn.execute(
        """INSERT INTO jobs (
            request_id, platform, suite_id, pool, status, created_at, organisation_id, workspace_id
        ) VALUES (?, 'web', 'messaging', 'web', 'failed', '2026-12-01T00:00:00+00:00', ?, ?)""",
        (request_id, org_id, workspace_id),
    )
    store.conn.commit()
    client.post("/api/admin/session", json={"email": "admin@example.com", "password": "correct-horse"})
    rows = client.get("/api/workspace/records?kind=jobs").json()["rows"]
    assert rows[0]["specification"] == "SPEC-18"
    assert rows[0]["jira_id"] == "SHP-13"
    assert rows[0]["prd_href"] == "/prd/QH-24"
    assert rows[0]["mr_urls"] == ["https://github.com/example/shop/pull/43"]
    page = client.get("/workspace/jobs")
    assert "Jira issue" in page.text
    assert "Specification" in page.text
    assert ">MR<" in page.text


def test_quality_center_links_specification_jira_mr_and_bug_review(tmp_path):
    client, store = _client(tmp_path)
    org_id, workspace_id = _add_request(store, "QH-2009", "failed")
    store.conn.execute(
        "UPDATE requests SET thread_ts = '8.8', slack_channel = 'C1', plan_ticket = 'SHP-16' WHERE public_id = 'QH-2009'"
    )
    request_id = store.conn.execute("SELECT id FROM requests WHERE public_id = 'QH-2009'").fetchone()["id"]
    store.conn.execute(
        """INSERT INTO specifications (
            requester, slack_channel, thread_ts, brief, status, created_at, mr_url,
            organisation_id, workspace_id, confluence_page_id
        ) VALUES ('U1', 'C1', '8.8', 'SPEC-16', 'finished', '2026-12-01T00:00:00+00:00',
                  'https://github.com/example/shop/pull/49', ?, ?, 'QH-23')""",
        (org_id, workspace_id),
    )
    store.conn.execute(
        """INSERT INTO jobs (
            request_id, platform, suite_id, pool, status, created_at, organisation_id, workspace_id
        ) VALUES (?, 'web', 'messaging', 'web', 'failed', '2026-12-01T00:00:00+00:00', ?, ?)""",
        (request_id, org_id, workspace_id),
    )
    store.conn.execute(
        """INSERT INTO bugs (
            request_id, requester, bug_key, status, created_at, organisation_id, workspace_id,
            reviewed_by, review_decision
        ) VALUES (?, 'U1', 'NOR-1017', 'validated', '2026-12-01T00:00:00+00:00', ?, ?, 'U-reviewer', 'approved')""",
        (request_id, org_id, workspace_id),
    )
    store.conn.commit()
    client.post("/api/admin/session", json={"email": "admin@example.com", "password": "correct-horse"})
    jobs = client.get("/api/workspace/records?kind=qa").json()["rows"]
    assert jobs[0]["specification"] == "SPEC-16"
    assert jobs[0]["jira_id"] == "SHP-16"
    assert jobs[0]["mr_urls"] == ["https://github.com/example/shop/pull/49"]
    bugs = client.get("/api/workspace/records?kind=bugs").json()["rows"]
    assert bugs[0]["specification"] == "SPEC-16"
    assert bugs[0]["jira_id"] == "SHP-16"
    assert bugs[0]["bug_jira_id"] == "NOR-1017"
    assert "https://github.com/example/shop/pull/49" in bugs[0]["mr_urls"]
    assert bugs[0]["review_decision"] == "approved"
    assert bugs[0]["reviewed_by"] == "U-reviewer"
    page = client.get("/workspace/qa")
    assert "Bug Jira ID" in page.text
    assert "Reviewed by" in page.text
    declined = client.get("/workspace/qa?tab=bugs")
    assert declined.status_code == 200


def test_created_running_work_appears_in_live_task(tmp_path):
    client, store = _client(tmp_path)
    request = store.create("U1", "C1", "live.ts", None, canary_suite())
    store.conn.execute("UPDATE requests SET status = 'running' WHERE id = ?", (request.id,))
    store.conn.execute("UPDATE jobs SET status = 'running' WHERE request_id = ?", (request.id,))
    store.conn.commit()
    stored = store.conn.execute(
        "SELECT organisation_id, workspace_id, status FROM requests WHERE id = ?", (request.id,)
    ).fetchone()
    job = store.conn.execute(
        "SELECT organisation_id, workspace_id, status FROM jobs WHERE request_id = ?", (request.id,)
    ).fetchone()
    assert stored["organisation_id"] is not None
    assert stored["workspace_id"] is not None
    assert job["organisation_id"] == stored["organisation_id"]
    assert job["status"] == "running"
    client.post("/api/admin/session", json={"email": "admin@example.com", "password": "correct-horse"})
    overview = client.get("/api/workspace/overview").json()
    titles = [row["title"] for row in overview["active_work"]]
    assert request.public_id in titles
    live = next(row for row in overview["active_work"] if row["title"] == request.public_id)
    assert live["status"] == "running"
    assert live["children"]
    assert live["children"][0]["status"] == "running"
    page = client.get("/workspace")
    assert "Live task" in page.text
    assert "active_work" in page.text
    assert 'target="_blank"' in page.text
    assert "(row.children || []).forEach" not in page.text
    agents = client.get("/workspace/agents")
    assert "workspaceTimer" in agents.text
    assert "Model not recorded" in agents.text


def test_unscoped_insert_is_attached_to_the_default_workspace(tmp_path):
    client, store = _client(tmp_path)
    store.conn.execute(
        """INSERT INTO requests (
            public_id, requester, status, team, application, platforms, areas,
            environment, test_type, slack_channel, form_message_ts, created_at
        ) VALUES ('QH-2099', 'U1', 'running', 'shop', 'web', '[]', '[]', 'staging', 'full',
                  'C1', 'QH-2099', '2026-12-24T12:00:00+00:00')"""
    )
    store.conn.commit()
    row = store.conn.execute(
        "SELECT organisation_id, workspace_id FROM requests WHERE public_id = 'QH-2099'"
    ).fetchone()
    assert row["organisation_id"] is not None
    assert row["workspace_id"] is not None
    client.post("/api/admin/session", json={"email": "admin@example.com", "password": "correct-horse"})
    overview = client.get("/api/workspace/overview").json()
    assert any(item["title"] == "QH-2099" and item["status"] == "running" for item in overview["active_work"])


def test_dashboard_shows_the_stored_run_source(tmp_path):
    client, store = _client(tmp_path)
    _add_request(store, "QH-2101", "passed")
    store.conn.execute(
        """INSERT INTO requests (
            public_id, requester, status, team, application, platforms, areas,
            environment, test_type, slack_channel, form_message_ts, created_at
        ) VALUES ('QH-2105', 'ide-user', 'passed', 'shop', 'web', '[]', '[]', 'staging', 'full',
                  'IDE', 'QH-2105', '2026-12-24T12:00:00+00:00')"""
    )
    store.conn.execute(
        """INSERT INTO requests (
            public_id, requester, status, team, application, platforms, areas,
            environment, test_type, slack_channel, form_message_ts, created_at, source
        ) VALUES ('QH-2102', 'ide-user', 'running', 'shop', 'web', '[]', '[]', 'staging', 'full',
                  'IDE', 'QH-2102', '2026-12-24T12:00:00+00:00', 'terminal')"""
    )
    store.conn.execute(
        """INSERT INTO requests (
            public_id, requester, status, team, application, platforms, areas,
            environment, test_type, slack_channel, form_message_ts, created_at, source
        ) VALUES ('QH-2103', 'ide-user', 'queued', 'shop', 'web', '[]', '[]', 'staging', 'full',
                  'IDE', 'QH-2103', '2026-12-24T12:00:00+00:00', 'ide')"""
    )
    store.conn.execute(
        """INSERT INTO requests (
            public_id, requester, status, team, application, platforms, areas,
            environment, test_type, slack_channel, form_message_ts, created_at, source
        ) VALUES ('QH-2104', 'admin@example.com', 'failed', 'shop', 'web', '[]', '[]', 'staging', 'full',
                  'IDE', 'QH-2104', '2026-12-24T12:00:00+00:00', 'workspace')"""
    )
    store.conn.commit()
    client.post("/api/admin/session", json={"email": "admin@example.com", "password": "correct-horse"})
    payload = client.get("/api/workspace/records?kind=requests").json()["rows"]
    rows = {row["public_id"]: row["source_label"] for row in payload}
    requesters = {row["public_id"]: row["requester_label"] for row in payload}
    assert rows["QH-2101"] == "Slack"
    assert rows["QH-2102"] == "terminal"
    assert rows["QH-2103"] == "IDE"
    assert rows["QH-2104"] == "workspace"
    assert rows["QH-2105"] == "IDE"
    assert requesters["QH-2101"] == "Name not recorded"
    assert requesters["QH-2102"] == "Name not recorded"
    assert requesters["QH-2103"] == "Name not recorded"
    assert requesters["QH-2104"] == "admin@example.com"
    overview = client.get("/api/workspace/overview").json()
    live = {row["title"]: row["source_label"] for row in overview["active_work"]}
    assert live["QH-2102"] == "terminal"
    assert live["QH-2103"] == "IDE"
    page = client.get("/workspace")
    assert "row.source" in page.text
    assert 'id="workspace-chat"' in page.text
    assert "data-chat-start" in page.text
    requests_page = client.get("/workspace/requests")
    assert "Source" in requests_page.text
    assert "source_label" in requests_page.text


def test_approvals_page_can_approve_or_request_a_prd_change(tmp_path):
    from ondemand.service import Service
    from test_canary_poc import FakeGitLab
    from test_keyword import ChannelSlack

    store = Store(tmp_path / "ondemand.sqlite")
    bootstrap_admin(store, email="admin@example.com", password="correct-horse")
    slack = ChannelSlack()
    service = Service(store, FakeGitLab(), slack, public_url="http://test")
    client = TestClient(create_app(service, signing_secret="s"))
    service.begin_specify("C1", {"user": "U1", "ts": "8.1"}, "Add a gift note on the cart")
    spec = store.conn.execute("SELECT id FROM specifications ORDER BY id DESC LIMIT 1").fetchone()
    assert service.start_specify("U1", str(spec["id"]), False) is None
    waiting = store.specification(spec["id"])
    assert waiting["status"] == "WAITING_PRD_APPROVAL"
    denied = client.post(f"/api/workspace/specifications/{spec['id']}/review", json={"decision": "approve"})
    assert denied.status_code == 401
    client.post("/api/admin/session", json={"email": "admin@example.com", "password": "correct-horse"})
    page = client.get("/workspace/approvals")
    assert "Approve" in page.text
    assert "Request change" in page.text
    assert "Reviewed" in page.text
    assert "data-review-reviewed" in page.text
    assert "data-review-comment" in page.text
    assert "review-card" in page.text
    assert "data-view-spec" in page.text
    assert "id='spec-side'" in page.text
    assert ">View</button>" in page.text
    assert "Open in new tab" in page.text
    assert "id='spec-side-open'" in page.text
    assert "spec-prd" in page.text
    assert "Version history" in page.text
    assert "spec-side-history" in page.text
    assert "<details class=\"spec-side-history\">" in page.text or "<details class='spec-side-history'>" in page.text
    assert "Draft specification" not in page.text
    assert "requester_label" in page.text
    assert "source_label" in page.text
    records = client.get("/api/workspace/records?kind=approvals").json()["rows"]
    assert records
    assert records[0]["requester_label"] == "Name not recorded"
    assert records[0]["source_label"] == "Slack"
    empty = client.post(
        f"/api/workspace/specifications/{spec['id']}/review",
        json={"decision": "change", "comment": ""},
    )
    assert empty.status_code == 400
    changed = client.post(
        f"/api/workspace/specifications/{spec['id']}/review",
        json={"decision": "change", "comment": "Show the note under the price."},
    )
    assert changed.status_code == 200
    history = changed.json()
    assert history["draft"]
    assert history["prd_href"].startswith("/prd/")
    assert history["status"] == "WAITING_PRD_APPROVAL"
    assert history["history"][-1]["change_note"] == "Show the note under the price."
    assert "Show the note under the price." in history["history"][-1]["proposed_fix"]
    blocked = client.post(
        f"/api/workspace/specifications/{spec['id']}/review",
        json={"decision": "approve"},
    )
    assert blocked.status_code == 400
    assert "reviewed" in blocked.json()["error"].lower()
    marked = client.post(
        f"/api/workspace/specifications/{spec['id']}/review",
        json={"decision": "reviewed"},
    )
    assert marked.status_code == 200
    assert marked.json()["prd_status"] == "REVIEWED"
    assert store.specification(spec["id"])["status"] == "WAITING_PRD_APPROVAL"
    approved = client.post(
        f"/api/workspace/specifications/{spec['id']}/review",
        json={"decision": "approve"},
    )
    assert approved.status_code == 200
    row = store.specification(spec["id"])
    assert row["prd_status"] == "APPROVED"
    assert row["status"] == "tickets"
    assert row["approver"]
