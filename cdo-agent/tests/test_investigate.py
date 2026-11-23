import json
from pathlib import Path

from cdo_agent.investigate import TOOLS, add_dirs, build_prompt, read_outputs, read_tools, tools_for, denied_tools


def test_tools_are_read_only():
    writes = [t for t in TOOLS if any(w in t for w in ("addComment", "editJira", "transition", "createJira", "send_message", "update"))]
    assert writes == []
    assert not [t for t in TOOLS if t.startswith(("Write", "Edit"))]  # writes come only from tools_for()


def test_tools_for_confines_write_and_edit_to_the_absolute_state_dir(tmp_path, cfg):
    d = tmp_path / "state" / "MES-1"
    tools = tools_for(d, cfg.connectors)
    assert "Write" not in tools and "Edit" not in tools  # bare rules let claude -p write anywhere
    abs_dir = str(d.resolve())
    # Edit(path) rules govern the Write tool too; Write(path) rules are ignored by Claude Code.
    assert [t for t in tools if t.startswith(("Write", "Edit"))] == [f"Edit(/{abs_dir}/**)"]
    assert abs_dir.startswith("/") and f"Edit(//{abs_dir[1:]}/**)" in tools
    assert set(read_tools(cfg.connectors)) <= set(tools)


def test_prompt_points_to_skill_state_dir_and_note(tmp_path):
    p = build_prompt("MES-1", "Summary: x", Path("/agent/skills/investigate-ticket/SKILL.md"), tmp_path, note="add Datadog link")
    assert "/agent/skills/investigate-ticket/SKILL.md" in p and str(tmp_path) in p
    assert "add Datadog link" in p and "Summary: x" in p


def test_read_outputs_complete_partial_and_missing(tmp_path):
    assert read_outputs(tmp_path) is None
    (tmp_path / "result.json").write_text(json.dumps({"status": "partial"}))
    assert read_outputs(tmp_path).partial is True
    (tmp_path / "result.json").write_text(json.dumps({"status": "done", "needs_code_fix": True}))
    assert read_outputs(tmp_path) is None  # done but no draft yet
    (tmp_path / "draft_comment.md").write_text("draft")
    (tmp_path / "findings.md").write_text("findings")
    out = read_outputs(tmp_path)
    assert (out.draft, out.findings, out.needs_code_fix, out.partial) == ("draft", "findings", True, False)


def test_add_dirs_only_existing_repos(cfg):
    (cfg.repos_root / "messaging").mkdir(parents=True)
    assert add_dirs(cfg) == [cfg.repos_root / "messaging"]


def test_read_tools_use_the_configured_connector_prefixes(cfg):
    tools = read_tools(cfg.connectors)
    assert "mcp__A__getJiraIssue" in tools and "mcp__D__search_datadog_logs" in tools
    assert not [t for t in tools if t.startswith("mcp__claude_ai_")]


def test_read_tools_allow_rtk_rewritten_git_reads(cfg):
    tools = read_tools(cfg.connectors)
    assert "Bash(rtk git log:*)" in tools and "Bash(rtk git show:*)" in tools


def test_denied_tools_cover_jira_confluence_slack_gitlab_and_git_output(cfg):
    deny = denied_tools(cfg.connectors)
    for name in ("addCommentToJiraIssue", "editJiraIssue", "transitionJiraIssue", "createJiraIssue",
                 "createIssueLink", "addWorklogToJiraIssue", "createConfluencePage", "updateConfluencePage",
                 "createConfluenceFooterComment", "createConfluenceInlineComment"):
        assert f"mcp__A__{name}" in deny
    for name in ("slack_send_message", "slack_send_message_draft", "slack_schedule_message",
                 "slack_add_reaction", "slack_create_canvas", "slack_update_canvas"):
        assert f"mcp__S__{name}" in deny
    assert "mcp__claude_ai_Gitlab__*" in deny
    for git in ("git log", "git show", "rtk git log", "rtk git show"):
        assert f"Bash({git} --output*)" in deny and f"Bash({git} *--output*)" in deny
    assert not set(deny) & set(tools_for(Path("/s/MES-1"), cfg.connectors))


def test_investigation_can_read_slack_threads_but_never_write():
    from cdo_agent.config import DEFAULT_CONNECTORS
    from cdo_agent.investigate import denied_tools, read_tools
    tools = read_tools(DEFAULT_CONNECTORS)
    assert "mcp__claude_ai_Slack__slack_read_thread" in tools
    assert "mcp__claude_ai_Slack__slack_read_channel" in tools
    assert not [t for t in tools if "send" in t or "canvas" in t or "reaction" in t]
    assert "mcp__claude_ai_Slack__slack_send_message" in denied_tools(DEFAULT_CONNECTORS)


def test_prompts_forbid_changing_customer_data(tmp_path):
    sk = Path("/agent/skills/investigate-ticket/SKILL.md")
    for kw in ({}, {"note": "shorter"}, {"plan_only": True}, {"plan_only": True, "note": "more"}):
        p = build_prompt("MES-1", "Summary: x", sk, tmp_path, **kw)
        assert "never delete, update or send customer data or messages" in p.lower()
        assert "needs a human" in p


def test_investigation_prompt_has_the_stop_rules(tmp_path):
    p = build_prompt("MES-1", "brief", Path("/s/SKILL.md"), tmp_path)
    assert "Stop rules" in p
    assert "root cause is verified" in p and "15 tool calls without new evidence" in p
    assert '"partial"' in p and "needs_deeper" in p and "do not redo step 1" in p.lower()


def test_plan_prompt_stops_after_the_plan_and_never_queries_logs(tmp_path):
    p = build_prompt("MES-1", "brief", Path("/s/SKILL.md"), tmp_path, plan_only=True)
    assert "Never query logs" in p and "Stop after the inputs, QA THINKING and the plan" in p


def test_read_outputs_reads_the_repo(tmp_path):
    (tmp_path / "draft_comment.md").write_text("d")
    (tmp_path / "result.json").write_text(json.dumps({"status": "done", "needs_code_fix": True, "repo": " hydra "}))
    assert read_outputs(tmp_path).repo == "hydra"
    (tmp_path / "result.json").write_text(json.dumps({"status": "done"}))
    assert read_outputs(tmp_path).repo == ""
