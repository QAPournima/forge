import json
from pathlib import Path

import pytest

from cdo_agent import fix, gitops
from cdo_agent.config import DEFAULT_CONNECTORS, RepoFix

CONN = {"atlassian": "mcp__A", "datadog": "mcp__D", "slack": "mcp__S"}
HYDRA = RepoFix("hydra", "example/group/app", install=("pnpm", "install"),
                checks=(("test", ("pnpm", "--filter", "aw-web", "exec", "vitest", "run")), ("lint", ("pnpm", "lint"))),
                test_one=("pnpm", "--filter", "aw-web", "exec", "vitest", "run", "{files}"), check_kind="frontend")
MESSAGING = RepoFix("messaging", "example/group/service", checks=(("test", ("yarn", "test")),), check_kind="backend")
OTHER = RepoFix("internal-api", "example/group/internal", checks=(("test", ("yarn", "test")),))


def tools(repo=HYDRA, tmp="/w"):
    return fix.fix_tools(Path(tmp) / "wt", Path(tmp) / "canary/tmp-artifacts/cdo-fix/MES-1", repo, Path(tmp) / "canary", CONN)


def test_the_allow_list_writes_only_in_the_worktree_and_the_ticket_artifacts(tmp_path):
    t = tools(tmp=tmp_path)
    wt, art = (tmp_path / "wt").resolve(), (tmp_path / "canary/tmp-artifacts/cdo-fix/MES-1").resolve()
    assert [x for x in t if x.startswith(("Edit", "Write"))] == [f"Edit(/{wt}/**)", f"Edit(/{art}/**)"]
    assert "Read" in t and "Grep" in t and "Bash(git diff:*)" in t and "Bash(git status:*)" in t
    assert "Bash(pnpm lint:*)" in t and "Bash(pnpm --filter aw-web exec vitest run:*)" in t
    assert "Bash(rtk pnpm lint:*)" in t
    assert not [x for x in t if "slack_send" in x or "addComment" in x or "glab" in x or "gitlab" in x.lower()]


def test_only_the_frontend_check_may_be_run_and_only_against_localhost(tmp_path):
    py = tmp_path / "canary" / ".venv" / "bin" / "python"
    rule = [x for x in tools(tmp=tmp_path) if "CANARY_BASE_URL" in x]
    assert rule == [f"Bash(CANARY_STAGE=local CANARY_BASE_URL=http://localhost:* {py} {tmp_path}/canary/tmp-artifacts/cdo-fix/MES-1/*)"]
    assert not [x for x in tools(MESSAGING, tmp=tmp_path) if "CANARY" in x]      # backend checks run on staging, later
    assert not [x for x in tools(OTHER, tmp=tmp_path) if "CANARY" in x]


def test_the_deny_list_covers_every_write_path(tmp_path):
    d = fix.fix_denied(CONN, tmp_path / "Frontend_Test")
    for sub in ("commit", "push", "checkout", "reset", "stash", "rebase"):
        assert f"Bash(git {sub}:*)" in d and f"Bash(rtk git {sub}:*)" in d
    for rule in ("Bash(glab *)", "Bash(rtk glab *)", "mcp__claude_ai_Gitlab__*", "Bash(curl *)", "Bash(wget *)",
                 "Bash(npm publish*)", "Bash(yarn publish*)", "Bash(pnpm publish*)", "Bash(git -C *)",
                 "Bash(git diff --output*)", "Bash(git status --output*)", "mcp__A__addCommentToJiraIssue",
                 "mcp__A__transitionJiraIssue", "mcp__S__slack_send_message", "Read(**/.env)"):
        assert rule in d, rule
    assert any("pytest" in r and "Frontend_Test" in r for r in d) and any("runner" in r for r in d)
    assert "Bash(pytest*)" not in d and "Bash(*pytest*)" not in d          # other repos may need pytest


def test_the_allow_list_never_contains_a_denied_rule(tmp_path):
    allowed, denied = set(tools(tmp=tmp_path)), set(fix.fix_denied(CONN, tmp_path / "canary"))
    assert not allowed & denied


def test_check_names_and_specs():
    assert fix.check_id("MES-1234") == "mes_1234"
    assert fix.check_spec("frontend", "MES-1234") == "frontend:tmp-artifacts/cdo-fix/MES-1234/check_mes_1234.py"
    assert fix.check_spec("backend", "MES-1234") == "backend:cdo_fix_mes_1234"
    assert fix.check_spec("", "MES-1234") is None
    from cdo_agent.validation import parse_check
    assert parse_check(fix.check_spec("frontend", "MES-1234"))[0] == "frontend"
    assert parse_check(fix.check_spec("backend", "MES-1234")) == ("backend", "cdo_fix_mes_1234")


def test_plan_files_are_read_and_unknown_risks_are_dropped(tmp_path):
    assert fix.read_plan(tmp_path) is None
    (tmp_path / "fix_plan.md").write_text("Root cause: wrong id.")
    (tmp_path / "fix_plan.json").write_text(json.dumps({"status": "plan", "files": ["a.ts"], "risks": ["auth", "weather"]}))
    p = fix.read_plan(tmp_path)
    assert (p.text, p.files, p.risks) == ("Root cause: wrong id.", ("a.ts",), ("auth",))
    (tmp_path / "fix_plan.json").write_text("not json")
    assert fix.read_plan(tmp_path) is None
    (tmp_path / "fix_plan.json").write_text(json.dumps({"status": "plan", "risks": "auth"}))
    assert fix.read_plan(tmp_path).risks == ()


def test_the_plan_prompt_is_read_only_and_carries_the_data_rule(tmp_path):
    p = fix.plan_prompt("MES-1", "Wrong id", "hydra", HYDRA, tmp_path, note="also cover groups")
    assert p.startswith("FIX PLAN") and "Read-only" in p and "never delete, update or send customer data" in p
    assert "also cover groups" in p and "Playwright" in p
    assert f"Read {fix.FIX_SKILL}" in p and fix.FIX_SKILL.is_file()


def test_the_fix_ticket_skill_asks_for_why_and_what_we_achieve():
    text = fix.FIX_SKILL.read_text()
    for part in ("why it matters", "What we change and why", "What we achieve", "How we prove it"):
        assert part in text


def test_the_fix_prompt_names_the_worktree_the_skill_and_the_evidence_rule(tmp_path):
    p = fix.fix_prompt("MES-1", "Wrong id", "hydra", HYDRA, tmp_path / "wt", tmp_path / "st", tmp_path / "art",
                       tmp_path / "canary", "the plan", tmp_path / "SKILL.md", note="handle null")
    assert p.startswith("FIX ticket MES-1") and str(tmp_path / "wt") in p and f"Read {tmp_path / 'SKILL.md'}" in p
    assert "pnpm lint" in p and "handle null" in p and "the plan" in p
    assert "Evidence (screenshots, video, output) stays in" in p and "never write customer data" in p.lower().replace("never write customer data or messages", "never write customer data")
    assert "never delete, update or send customer data" in p
    assert "CANARY_STAGE=local" in p and "templates/verify_fix_live_template.py" in p
    b = fix.fix_prompt("MES-1", "x", "messaging", MESSAGING, "/w", "/s", "/a", "/c", "plan", None)
    assert "Do not run it" in b and "Read " not in b.split("Rules:")[0].split("4.")[1]
    assert "no live check" in fix.fix_prompt("MES-1", "x", "internal-api", OTHER, "/w", "/s", "/a", "/c", "plan", None)


def test_fix_result_is_read_and_checked(tmp_path):
    assert fix.read_result(tmp_path) is None
    (tmp_path / "fix_result.json").write_text(json.dumps({"status": "done", "summary": ["a", "b", {"x": 1}]}))
    r = fix.read_result(tmp_path)
    assert (r.status, r.summary) == ("done", ("a", "b"))
    (tmp_path / "fix_result.json").write_text(json.dumps({"status": "blocked", "why": "needs a migration"}))
    assert fix.read_result(tmp_path).why == "needs a migration"
    (tmp_path / "fix_result.json").write_text(json.dumps({"status": "maybe"}))
    assert fix.read_result(tmp_path) is None


def test_compile_error(tmp_path):
    ok, bad = tmp_path / "ok.py", tmp_path / "bad.py"
    ok.write_text("x = 1\n")
    bad.write_text("def (:\n")
    assert fix.compile_error(ok) is None and "SyntaxError" in fix.compile_error(bad)
    assert fix.compile_error(tmp_path / "missing.py")


def test_the_review_message_has_everything_the_owner_needs():
    changes = [gitops.Change("src/a.ts", 5, 1), gitops.Change("src/a.test.ts", 20, 0)]
    t = fix.review_text("MES-1", commit="c" * 40, branch="fix/MES-1/x", changes=changes, summary=["Use the group id"],
                        tests="src/a.test.ts", proof_out="FAIL then Tests 3 passed",
                        checks=[("test", True, ""), ("lint", False, "x")], check_spec="frontend:tmp-artifacts/cdo-fix/MES-1/c.py",
                        evidence="Screenshot: /tmp/s.png", title="Wrong id", description="Body text", dry_run=True)
    for want in ("cccccccc", "fix/MES-1/x", "`src/a.ts` (+5 -1)", "Use the group id", "src/a.test.ts", "Tests 3 passed",
                 ":x: lint", ":white_check_mark: test", "frontend:tmp-artifacts", "/tmp/s.png", "MES-1: Wrong id",
                 "Body text", "Reply `approve`", "Nothing was pushed"):
        assert want in t, want


def test_the_mr_description_and_title():
    assert fix.mr_title("MES-1", "Wrong id") == "MES-1: Wrong id"
    d = fix.mr_description("MES-1", ["a"], ["`x.ts` (+1 -0)"], "x.test.ts", "red then green", [("test", True, "")],
                           None, "", "https://jira/browse/MES-1")
    assert "https://jira/browse/MES-1" in d and "- test: passed" in d and "No live check" in d and "draft" in d


def test_canary_texts_never_name_the_real_key():
    key = "MES-4242"
    prompt_summary = "Fixed MES-4242 after MES-100 showed it; see mes-4242 too"
    texts = [fix.canary_branch(key), fix.canary_title(), fix.canary_commit_message(), fix.canary_description(prompt_summary, key)]
    assert all(key.lower() not in t.lower() and "MES-100" not in t for t in texts)
    assert all("MES-000" in t for t in texts) and fix.canary_branch(key) == fix.canary_branch(key)
    assert fix.canary_branch("MES-1") != fix.canary_branch("MES-2")
    assert fix.scrub("see MES-4242, AW-9 and mes-4242", key) == "see MES-000, MES-000 and MES-000"


def test_canary_result_is_scrubbed(tmp_path):
    assert fix.read_canary_result(tmp_path) is None
    (tmp_path / "canary_result.json").write_text(json.dumps({"durable": True, "summary": "Covers MES-4242 groups"}))
    assert fix.read_canary_result(tmp_path, "MES-4242") == (True, "Covers MES-000 groups")
    (tmp_path / "canary_result.json").write_text(json.dumps({"durable": "yes"}))
    assert fix.read_canary_result(tmp_path) is None


def test_fix_prompt_tells_the_session_to_run_commands_plainly_and_name_a_refused_one(tmp_path):
    for note in (None, "handle null"):
        p = fix.fix_prompt("MES-1", "x", "hydra", HYDRA, "/w", "/s", "/a", "/c", "plan", None, note)
        assert "exactly as listed" in p and "no `cd`, pipes, `&&`, redirects or `2>&1`" in p
        assert "output is returned in full" in p and "name that command in `why`" in p


def test_fix_tools_do_not_allow_tail_head_or_grep_as_bash():
    tools = fix.fix_tools("/w", "/a", HYDRA, "/c", DEFAULT_CONNECTORS)
    assert not any(t.startswith(("Bash(tail", "Bash(head", "Bash(grep", "Bash(rtk tail", "Bash(rtk head")) for t in tools)
