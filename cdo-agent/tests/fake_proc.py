"""A fake process runner for Phase 2: stands in for subprocess.run for git, glab and the repo's own commands.
Nothing real runs. Every call is recorded; `assert_safe` checks the recorded calls against the hard rules."""

import json
import re
import shutil
import subprocess
from pathlib import Path

BASE, COMMIT = "b" * 40, "c" * 40
RED = (1, "FAIL src/a.test.ts > fixes the thing\nTests  1 failed | 2 passed")
GREEN = (0, "Tests  3 passed")


def done(rc=0, out="", err=""):
    return subprocess.CompletedProcess([], rc, stdout=out, stderr=err)


class FakeProc:
    def __init__(self):
        self.calls = []                       # {"cmd": [...], "cwd": str, "env": dict | None}
        self.heads = {}                       # worktree path -> head sha
        self.numstat = [("src/a.ts", 5, 1), ("src/a.test.ts", 20, 0)]
        self.diff_text = "+ a harmless line\n"
        self.dirty = ""                       # `git status --porcelain` output
        self.remote = {}                      # branch -> sha on the remote
        self.push_rc = 0
        self.mr = {"iid": 7, "web_url": "https://ci.example.com/mr/7", "draft": True}
        self.base_tests, self.fix_tests = RED, GREEN      # (rc, output) of the single-test run, at base and in the fix
        self.fail = []                        # (substring of the command text, rc, output)
        self.commit_sha = COMMIT
        self.staged = set()                   # worktrees with staged, uncommitted changes
        self.always_pending = True            # `git add -A` finds changes (False: the tree is already committed)
        self.ticket = "MES-1"
        self.qodo_findings = []               # findings the fake Qodo review returns
        self.qodo_polls = 0                   # status calls that answer "still running" (exit 2) first
        self.qodo_raise = None                # an exception the qodo CLI call raises
        self.check_passed = True              # what the ticket check writes into results.json

    # --- helpers for tests ---
    def texts(self):
        return [" ".join(c["cmd"]) for c in self.calls]

    def find(self, *words):
        return [c for c in self.calls if all(w in " ".join(c["cmd"]) for w in words)]

    def cmds(self, *prefix):
        """Calls whose argv starts with the prefix (unlike find, a path in the command cannot match)."""
        return [c for c in self.calls if c["cmd"][:len(prefix)] == list(prefix)]

    def pushes(self):
        return self.cmds("git", "push")

    def assert_safe(self):
        """Hard rules: pushes are plain `git push origin <branch>`; nothing is forced; no worktree remove --force."""
        for c in self.calls:
            cmd = c["cmd"]
            if cmd[:2] == ["git", "push"]:
                assert len(cmd) == 4 and cmd[2] == "origin" and not cmd[3].startswith(("-", "+")), cmd
            for bad in ("--force", "--force-with-lease", "--no-verify"):
                assert bad not in cmd, cmd
            if cmd[0] == "git":
                assert "-f" not in cmd, cmd

    # --- the runner ---
    def __call__(self, cmd, cwd=None, env=None, capture_output=True, text=True, timeout=None, **kw):
        cmd = [str(c) for c in cmd]
        self.calls.append({"cmd": cmd, "cwd": str(cwd) if cwd else "", "env": env})
        joined = " ".join(cmd)
        for sub, rc, out in self.fail:
            if sub in joined:
                return done(rc, out)
        if cmd[0].endswith("qodo"):
            return self._qodo(cmd)
        if cmd[0] == "git":
            return self._git(cmd, str(cwd or ""))
        if cmd[0] == "glab":
            return done(0, json.dumps(self.mr))
        if env and env.get("CANARY_OUT_DIR"):                # the ticket check: writes results.json like the real one
            out = Path(env["CANARY_OUT_DIR"])
            out.mkdir(parents=True, exist_ok=True)
            (out / "results.json").write_text(json.dumps({"stage": env["CANARY_STAGE"], "ticket_key": self.ticket,
                                                          "build": env["CANARY_BUILD"], "passed": self.check_passed}))
            (out / "after.png").write_bytes(b"png")
            return done(0 if self.check_passed else 1, "check ran")
        if "vitest" in joined or "test" in cmd[1:2] or "pytest" in joined:
            rc, out = self.base_tests if str(cwd).endswith(".base") else self.fix_tests
            return done(rc, out)
        return done(0, "ok")

    def _qodo(self, cmd):
        if self.qodo_raise:
            raise self.qodo_raise
        if cmd[2:3] == ["status"]:
            if self.qodo_polls:
                self.qodo_polls -= 1
                return done(2, json.dumps({"status": "running"}))
            return done(0, json.dumps({"findings": self.qodo_findings, "coverage_complete": True}))
        return done(0, "starting\n" + json.dumps({"operation_id": "op-1"}))

    def _git(self, cmd, cwd):
        sub = cmd[1]
        if sub == "worktree" and cmd[2] == "add":
            path = next(a for a in cmd[3:] if not a.startswith("-"))
            Path(path).mkdir(parents=True, exist_ok=True)
            self.heads[path] = BASE
            return done()
        if sub == "worktree" and cmd[2] == "remove":
            shutil.rmtree(cmd[3], ignore_errors=True)
            return done()
        if sub == "rev-parse":
            return done(0, self.heads.get(cwd, BASE) + "\n")
        if sub == "diff":
            if "--numstat" in cmd:
                return done(0, "".join(f"{a}\t{d}\t{p}\n" for p, a, d in self.numstat))
            if "--name-only" in cmd:
                if len(cmd) <= 5:                                    # no base: what is staged but not committed
                    return done(0, "src/a.ts\n" if cwd in self.staged else "")
                return done(0, "".join(f"{p}\n" for p, _, _ in self.numstat))
            return done(0, self.diff_text)
        if sub == "status":
            return done(0, self.dirty)
        if sub == "add":
            if self.always_pending:
                self.staged.add(cwd)
            return done()
        if sub == "commit":
            self.staged.discard(cwd)
            self.heads[cwd] = self.commit_sha
            return done(0, "[branch abc] done")
        if sub == "ls-remote":
            branch = cmd[-1]
            return done(0, f"{self.remote[branch]}\trefs/heads/{branch}\n" if branch in self.remote else "")
        if sub == "push":
            if self.push_rc == 0:
                self.remote[cmd[3]] = self.heads.get(cwd, BASE)
            return done(self.push_rc, "", "! [rejected]" if self.push_rc else "")
        return done()   # fetch, add, prune, branch ...
