"""Shared fakes for the Phase 2 tests: config, a Claude that writes plan / fix / canary files like the real
sessions, a fake GitLab for reads, a fake dev server, and a ready-made context. Nothing real runs."""

import json
from dataclasses import replace
from pathlib import Path

from cdo_agent.claude_call import ClaudeError, ClaudeResult
from cdo_agent.config import Phase2Settings, RepoFix, ValidationSettings
from cdo_agent.runner import Ctx
from cdo_agent.state import StateStore, TicketState
from tests.fake_proc import FakeProc
from tests.test_phase3 import HYDRA, MESSAGING
from tests.test_runner import NOW, FakeJira, FakeSlack, _seed

HYDRA_FIX = RepoFix(
    "hydra", "example/group/app", install=("pnpm", "install", "--frozen-lockfile"),
    checks=(("test", ("pnpm", "--filter", "aw-web", "exec", "vitest", "run")), ("lint", ("pnpm", "lint")),
            ("typecheck", ("pnpm", "typecheck"))),
    test_one=("pnpm", "--filter", "aw-web", "exec", "vitest", "run", "{files}"), check_kind="frontend",
    local_run={"command": ("pnpm", "--filter", "aw-web", "dev", "--port", "{port}"), "ready_path": "/", "timeout_s": 30})
MESSAGING_FIX = RepoFix(
    "messaging", "example/group/service", install=("yarn", "install", "--frozen-lockfile"),
    checks=(("test", ("yarn", "test")), ("lint", ("yarn", "lint"))), test_one=("yarn", "test", "{files}"),
    check_kind="backend")
OTHER_FIX = RepoFix("internal-api", "example/group/internal", checks=(("test", ("yarn", "test")),),
                    test_one=("yarn", "test", "{files}"))


def p2cfg(cfg, tmp_path, enabled=True, idle=1e9, **over):
    p2 = Phase2Settings(enabled=enabled, repos={"hydra": HYDRA_FIX, "messaging": MESSAGING_FIX,
                                                "internal-api": OTHER_FIX},
                        canary_project="example/group/checks", **over)
    v = ValidationSettings(canary_root=tmp_path / "canary", projects={"hydra": HYDRA, "messaging": MESSAGING},
                           max_wait_hours=48, check_timeout_minutes=15)
    (tmp_path / "canary" / "templates").mkdir(parents=True, exist_ok=True)
    (tmp_path / "repos" / "hydra").mkdir(parents=True, exist_ok=True)
    return replace(cfg, phase2=p2, validation=v, repos_root=tmp_path / "repos", repos=("hydra", "messaging"),
                   attention={"jira_comment": "always_ask"}, idle_hours=idle, ack_watch_hours=idle)


class P2Claude:
    """Writes what the real plan, fix and canary sessions write."""

    def __init__(self, canary_root, risks=(), mode="done", error=None, check_ok=True, leak_key=None,
                 durable=True, tests=True, intent="other"):
        self.intent = intent
        self.canary, self.risks, self.mode, self.error = Path(canary_root), list(risks), mode, error
        self.check_ok, self.leak_key, self.durable, self.tests = check_ok, leak_key, durable, tests
        self.calls = []

    def of(self, start):
        return [c for c in self.calls if c["prompt"].startswith(start)]

    def work_calls(self):
        return [c for c in self.calls if not c["prompt"].startswith("Reply intent")]

    def __call__(self, prompt, model, *, effort=None, allowed_tools=(), disallowed_tools=(), add_dirs=(), cwd,
                 max_budget_usd=None, timeout_s=None):
        self.calls.append({"prompt": prompt, "model": model, "effort": effort, "cwd": Path(cwd),
                           "allowed_tools": tuple(allowed_tools), "disallowed_tools": tuple(disallowed_tools),
                           "add_dirs": tuple(add_dirs), "cap": max_budget_usd, "timeout_s": timeout_s})
        cwd = Path(cwd)
        if prompt.startswith("Reply intent"):
            return ClaudeResult(json.dumps({"intent": self.intent}), 0.01)
        if prompt.startswith("FIX PLAN"):
            (cwd / "fix_plan.md").write_text("Root cause: the group id is read from the wrong field. I will change a.ts.")
            (cwd / "fix_plan.json").write_text(json.dumps({"status": "plan", "files": ["src/a.ts"], "risks": self.risks}))
            return ClaudeResult("done", 0.4)
        if prompt.startswith("FIX ticket"):
            if self.error:
                raise ClaudeError(self.error, 6.0)
            key = prompt.split()[2]
            art = self.canary / "tmp-artifacts" / "cdo-fix" / key
            art.mkdir(parents=True, exist_ok=True)
            if self.mode == "blocked":
                (art / "fix_result.json").write_text(json.dumps({"status": "blocked", "why": "needs a schema change"}))
                return ClaudeResult("done", 2.0)
            (cwd / "src").mkdir(exist_ok=True)
            (cwd / "src" / "a.ts").write_text("export const id = row.groupId;\n")
            if self.tests:
                (cwd / "src" / "a.test.ts").write_text("test('uses the group id', () => {});\n")
            if self.check_ok:
                (art / f"check_{key.lower().replace('-', '_')}.py").write_text("print('check')\n")
            (art / "fix_result.json").write_text(json.dumps({"status": "done", "summary": ["Read the group id", "Add a test"]}))
            return ClaudeResult("done", 3.0)
        if prompt.startswith("CANARY PROMOTE"):
            (cwd / "canary_result.json").write_text(json.dumps(
                {"durable": self.durable, "summary": f"Covers the group id {self.leak_key or ''}".strip()}))
            if self.durable:
                (cwd / "scenarios").mkdir(exist_ok=True)
                (cwd / "scenarios" / "group_id.py").write_text(f"# scenario {self.leak_key or ''}\n")
            return ClaudeResult("done", 1.0)
        if prompt.startswith("Read-only task"):      # the Slack intake read
            return ClaudeResult("[]", 0.0)
        raise AssertionError(f"unexpected prompt: {prompt[:40]}")


class FakeGitlab:
    """Reads only (find_mr / get_mr): `existing` is the MR the key search finds."""

    def __init__(self, existing=None):
        self.existing, self.paths, self.fail_next = existing, [], 0

    def __call__(self, path):
        self.paths.append(path)
        if self.fail_next:
            from cdo_agent.gitlab import GitlabError
            self.fail_next -= 1
            raise GitlabError("glab api: timed out")
        if "/merge_requests?" in path:
            return [{"iid": self.existing["iid"], "title": self.existing["title"],
                     "source_branch": self.existing["source_branch"]}] if self.existing else []
        if "/merge_requests/" in path:
            return self.existing
        raise AssertionError(path)


class FakeServer:
    pid, terminated = 1, False

    def poll(self):
        return None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


class Env:
    def __init__(self, cfg, tmp_path, idle=1e9, **claude):
        self.cfg = p2cfg(cfg, tmp_path, idle=idle)
        self.tmp = tmp_path
        self.store = StateStore(self.cfg.state_dir)
        _seed(self.store)
        self.jira, self.slack, self.proc, self.gl = FakeJira(), FakeSlack(), FakeProc(), FakeGitlab()
        self.claude = P2Claude(tmp_path / "canary", **claude)
        self.server, self.spawned = FakeServer(), []

    def ctx(self, now=NOW, dry_run=False):
        c = Ctx(cfg=self.cfg, store=self.store, jira=self.jira, slack=self.slack, claude=self.claude, now=now,
                dry_run=dry_run)
        c.gitlab_api, c.run_proc = self.gl, self.proc
        c.local_spawn = lambda argv, cwd, env: (self.spawned.append(list(argv)), self.server)[1]
        c.local_probe = lambda url: True
        return c

    def seed(self, step="gate1_done", repo="hydra", key="MES-1", fixd=None, **fields):
        st = TicketState(key, step=step, ticket_type="bug", summary="Wrong group id", needs_code_fix=True, repo=repo,
                         **fields)
        st.gate1 = {"channel": "D1", "ts": "1000.0", "last_seen_ts": "1003.0", "sent_draft": "d"}
        if fixd is not None:
            st.fix = fixd
        self.store.save(st)
        (self.store.dir(key) / "findings.md").write_text("findings")
        return st

    def reply(self, text, ts="1500.0"):
        self.slack.thread_replies = [*self.slack.thread_replies, {"ts": ts, "user": "U1", "text": text}]

    def posts(self):
        return [p[1] for p in self.slack.posts]

    def st(self, key="MES-1"):
        return self.store.load(key)
