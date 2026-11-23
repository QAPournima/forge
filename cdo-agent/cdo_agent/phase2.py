"""Phase 2: after Gate 1 on a bug that needs a code fix, the bot posts a fix plan, writes the fix in a worktree,
proves it in Python, shows the evidence in the Slack thread and, on `approve`, pushes and opens a DRAFT MR.
Then Phase 3 takes over. After Phase 3 `validated` it can offer a draft canary MR. It never merges.

Waiting steps (replies in the Gate 1 thread): fix_plan_pending (`ok` acts), fix_failed, mr_review_pending and
canary_review_pending (only `approve` acts). Every git or GitLab write is in gitops.py; Claude cannot commit or push.
runner.py imports this module, so the runner helpers are reached through _r().
"""

from __future__ import annotations

import shutil
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from cdo_agent import fix, gate1, gitlab, gitops, investigate, localrun, phase3, qodo, routing
from cdo_agent.claude_call import ClaudeError


def _r():
    from cdo_agent import runner   # late import: runner imports this module
    return runner


ACTIVE_STEPS = ("fix_plan_pending", "fixing", "fix_failed", "mr_review_pending", "canary_review_pending")


class NeedsYou(Exception):
    """An install, dev server or git step failed twice: stop and tell the person."""


def _thread(st) -> tuple[str, str]:
    return st.gate1["channel"], st.gate1["ts"]


def _say(ctx, st, text: str) -> str:
    return ctx.dm(text, _thread(st))[1]


def _ask(ctx, st, text: str) -> None:
    """A post that waits for a decision: an approve counts only after it (an approve sent before the evidence must not
    act on it); a change: or skip sent while the agent worked still counts."""
    ts = ""
    for msg in gate1.draft_messages(text, title="Fix") if len(text) > 3500 else [text]:
        ts = _say(ctx, st, msg)
    g = st.gate1
    # Only shown_ts moves: a change: or skip sent while the work ran is read next run; an approve must come after.
    g["shown_ts"] = max(g.get("shown_ts") or "0", ts, key=float)
    for k in ("ack_ts", "ack_at", "hinted_ts"):
        g.pop(k, None)


@contextmanager
def _using(st, ts: str):
    """The reply at `ts` is used up by the work in this block. If the work raises (budget, GitLab, a crash), the
    reply is put back so the next run acts on it again: a pushed branch must never lose its approve."""
    g = st.gate1
    previous = g.get("last_seen_ts")
    g["last_seen_ts"] = ts
    try:
        yield
    except Exception:
        g["last_seen_ts"] = previous
        raise


def _repo(ctx, st):
    return ctx.cfg.phase2.repos[st.repo]


def _canary_root(ctx) -> Path:
    return Path(ctx.cfg.validation.canary_root)


def _skip(ctx, st, what: str = "the fix") -> None:
    st.step = "skipped_by_user"
    st.fix["skipped_at"] = ctx.now.isoformat()
    kept = f" The worktree stays at {st.fix['worktree']} for {ctx.cfg.phase2.keep_days:g} days." if st.fix.get("worktree") else ""
    ctx.dm(f"OK, leaving {what} to you.{kept}", _thread(st))


# --- entry and the fix plan ---

def eligible(ctx, st) -> bool:
    p = ctx.cfg.phase2
    return bool(p.enabled and st.needs_code_fix and st.repo in p.repos and not _r()._comment_only(ctx, st)
                and not st.fix and not st.watch)


def step_entered(ctx, st) -> None:
    """gate1_done and gate1_done_dry_run: a fix plan when Phase 2 applies, else what always happened here."""
    if not eligible(ctx, st):
        _r().step_enter_watch(ctx, st)
        return
    plan = _run_plan(ctx, st)
    st.fix = {"stage": "", "risks": list(plan.risks), "plan": plan.text}
    _post_plan(ctx, st, plan)
    st.step = "fix_plan_pending"
    st.log("fix plan sent", ctx.now)


def _run_plan(ctx, st, note: str | None = None) -> fix.FixPlan:
    d = ctx.store.dir(st.key)
    for name in ("fix_plan.md", "fix_plan.json"):
        (d / name).unlink(missing_ok=True)
    prompt = fix.plan_prompt(st.key, st.summary, st.repo, _repo(ctx, st), d, note)
    _r()._ask_claude(ctx, "fix_plan", st.key, prompt, d, tools=fix.plan_tools(d, ctx.cfg.connectors),
                     deny=investigate.denied_tools(ctx.cfg.connectors), add_dirs=investigate.add_dirs(ctx.cfg), st=st)
    plan = fix.read_plan(d)
    if plan is None:
        raise RuntimeError("the fix plan ended without fix_plan.md and fix_plan.json")
    return plan


def _post_plan(ctx, st, plan: fix.FixPlan, intro: str = "") -> None:
    _ask(ctx, st, intro + fix.plan_text(st.key, ctx.url(st.key), st.summary, plan, st.repo))
    st.fix["plan_ts"] = st.gate1.get("shown_ts") or st.gate1["last_seen_ts"]


def step_fix_plan_pending(ctx, st) -> None:
    r = _r()
    decision = r._poll_thread(ctx, st, _thread(st), r.FIX_PLAN_WAIT)
    if decision is None:
        return
    st.log(f'user replied to the fix plan "{decision.text}"', ctx.now)
    with _using(st, decision.ts):
        if decision.action == "skip":
            _skip(ctx, st)
        elif decision.action == "change":
            if r._data_change_in_reply(ctx, st, decision.note, _thread(st)):
                return
            plan = _run_plan(ctx, st, decision.note)
            st.fix.update(risks=list(plan.risks), plan=plan.text)
            _post_plan(ctx, st, plan, "Updated fix plan:\n")
        else:
            st.step = "fixing"
            _say(ctx, st, "Thanks, writing the fix in a separate worktree. I'll post the evidence here before anything is pushed.")
            step_fixing(ctx, st)


# --- fixing: worktree, Claude session, Python proof ---

def _retry(fn):
    """One retry for install, dev server and git errors, then NeedsYou."""
    try:
        return fn()
    except (gitops.GitopsError, localrun.LocalRunError):
        try:
            return fn()
        except (gitops.GitopsError, localrun.LocalRunError) as e:
            raise NeedsYou(str(e)) from e


def step_fixing(ctx, st) -> None:
    r, f = _r(), st.fix
    if r._band(ctx) in ("no_new_investigations", "blocked"):   # before any worktree: a queued step leaves nothing behind
        ctx.say(f"{st.key}: budget band {r._band(ctx)}, the fix waits")
        return
    try:
        if f.get("stage") not in ("session_done", "committed"):
            _prepare(ctx, st)
            if not _session(ctx, st):
                return
        _prove_and_review(ctx, st)
    except NeedsYou as e:
        st.step = "needs_you"
        where = f" The worktree is at {f['worktree']}." if f.get("worktree") else ""
        _say(ctx, st, f":warning: I could not finish the fix for {st.key}: {str(e)[:500]}{where} I stopped; nothing was pushed.")


def _prepare(ctx, st) -> None:
    f, repo = st.fix, _repo(ctx, st)
    if f.get("stage"):
        return
    path = gitops.worktree_path(ctx.cfg.repos_root, st.repo, st.key)
    branch = f.get("branch") or gitops.branch_name(st.key, st.summary)
    base, _ = _retry(lambda: gitops.create_worktree(ctx.run_proc, ctx.cfg.repo_path(st.repo), path, branch,
                                                    repo.default_branch))
    f.update(worktree=str(path), branch=branch, base_sha=f.get("base_sha") or base)
    _retry(lambda: gitops.install(ctx.run_proc, path, repo.install))
    f["stage"] = "worktree"
    ctx.store.save(st)


def _failed(ctx, st, text: str, offered=()) -> None:
    f = st.fix
    f["offered"] = list(offered)
    st.step = "fix_failed"
    _ask(ctx, st, f":x: *{st.key}* the fix is not ready. {text}\nThe worktree is kept at {f.get('worktree')}. Nothing was "
                  f"pushed. Reply `change: <what to change>` to try again, or `skip` to leave the fix to you.")


def _session(ctx, st) -> bool:
    """The paid Claude session. False when it did not produce a fix (the thread was told)."""
    r, f, repo = _r(), st.fix, _repo(ctx, st)
    note = f.get("note")
    art = fix.artifacts_dir(_canary_root(ctx), st.key)
    art.mkdir(parents=True, exist_ok=True)
    (art / "fix_result.json").unlink(missing_ok=True)
    step = "fix_rework" if note else "fix_deep" if f.get("risks") else "fix"
    extra = {"escalation_reason": "high_risk_prod", "if_blocked": "fix"} if step == "fix_deep" else {}
    d = ctx.store.dir(st.key)
    skill = fix.skill_path(ctx.cfg, st.repo)
    prompt = fix.fix_prompt(st.key, st.summary, st.repo, repo, f["worktree"], d, art, _canary_root(ctx), f.get("plan", ""),
                            skill, note)
    dirs = [*investigate.add_dirs(ctx.cfg), d, _canary_root(ctx), *([skill.parent] if skill else [])]
    try:
        r._ask_claude(ctx, step, st.key, prompt, Path(f["worktree"]),
                      tools=fix.fix_tools(f["worktree"], art, repo, _canary_root(ctx), ctx.cfg.connectors),
                      deny=fix.fix_denied(ctx.cfg.connectors, _canary_root(ctx)), add_dirs=dirs, st=st,
                      timeout_s=ctx.cfg.phase2.fix_timeout_s, **extra)
    except routing.BudgetQueued:
        raise
    except ClaudeError as e:   # cap reached or timed out mid-fix: keep the worktree, say where it stopped
        _failed(ctx, st, f"The fix session stopped before it finished ({str(e)[:200]}).")
        return False
    f.pop("note", None)
    f["stage"] = "session_done"
    ctx.store.save(st)    # the session is paid for: a later error must never run it again
    result = fix.read_result(art)
    if result is None or result.status != "done":
        why = result.why if result and result.why else "it ended without a result"
        f["stage"] = "worktree"
        _failed(ctx, st, f"The fix session {'is blocked' if result else 'did not finish'}: {why[:300]}")
        return False
    f["summary"] = list(result.summary)
    return True


def _evidence(files) -> str:
    return "\n".join(f"Evidence: `{p}`" for p in files) or "No screenshot or video for this repo."


def _local_check(ctx, st, repo, sha: str):
    """Hydra: the app from the worktree on localhost, the ticket check against it (video and screenshot)."""
    out = ctx.store.dir(st.key) / "fix" / "local" / sha[:8]
    return _retry(lambda: localrun.run_local_check(
        worktree=st.fix["worktree"], local_run=repo.local_run, spec=st.fix["check_spec"], key=st.key, build=sha,
        canary_root=_canary_root(ctx), out_dir=out, timeout_s=ctx.cfg.validation.check_timeout_minutes * 60,
        run=ctx.run_proc, spawn=ctx.local_spawn, probe=ctx.local_probe))


def _qodo_start(ctx, st, path, sha: str) -> None:
    """Right after the review message: start the local Qodo review (read-only, async) and say so. Never raises."""
    f, p2 = st.fix, ctx.cfg.phase2
    if not p2.qodo_enabled:
        f.pop("qodo", None)
        return
    try:
        op, err = qodo.submit(ctx.run_proc, path, f["base_sha"],
                              qodo.build_context(st.key, f.get("plan", ""), f.get("summary"), ctx.url(st.key)),
                              p2.qodo_binary, artifacts_dir=fix.artifacts_dir(_canary_root(ctx), st.key))
    except Exception as e:   # noqa: BLE001 - a broken review must never stop the fix
        op, err = "", f"{type(e).__name__}: {e}"[:300]
    if err:
        f["qodo"] = {"status": "failed", "sha": sha, "operation_id": "", "count": 0, "error": err}
        _qodo_say(ctx, st, qodo.QodoResult("failed", error=err))
        return
    f["qodo"] = {"status": "running", "sha": sha, "operation_id": op, "started": ctx.now.isoformat(), "count": 0, "error": ""}
    ctx.store.save(st)
    _qodo_say(ctx, st, None, f":mag: Local Qodo review started on commit `{sha[:8]}` (base `{f['base_sha'][:8]}`). I'll post the "
                        f"findings here when it finishes (up to {p2.qodo_timeout_minutes} min).")


def _qodo_say(ctx, st, res, text: str = "") -> None:
    try:
        _say(ctx, st, text or qodo.review_section(res))
    except Exception:   # noqa: BLE001 - the notice is a courtesy; never change the ticket's step for it
        pass


def _qodo_collect(ctx, st) -> None:
    """One non-blocking status check of a running review; posts the result once. Never raises, never moves the step."""
    f, p2 = st.fix, ctx.cfg.phase2
    q = f.get("qodo") or {}
    if q.get("status") != "running" or q.get("sha") != f.get("reviewed_sha"):   # a stale review (older commit) is ignored
        return
    try:
        res = qodo.collect(ctx.run_proc, f["worktree"], p2.qodo_binary, q["operation_id"])
        if res.status == "running":
            if ctx.now - datetime.fromisoformat(q["started"]) < timedelta(minutes=p2.qodo_timeout_minutes):
                return
            res = qodo.QodoResult("timeout", q["operation_id"],
                                  error=f"did not finish in {p2.qodo_timeout_minutes} min (operation {q['operation_id']})")
    except Exception as e:   # noqa: BLE001
        res = qodo.QodoResult("failed", q.get("operation_id", ""), error=f"{type(e).__name__}: {e}"[:300])
    q.update(status=res.status, count=len(res.findings), still_open=res.still_open, error=res.error)
    ctx.store.save(st)
    _qodo_say(ctx, st, res)


def _qodo_mr_line(st) -> str:
    f = st.fix
    q = f.get("qodo") or {}
    if not q or q.get("sha") != f.get("reviewed_sha"):
        return ""
    return qodo.mr_line(qodo.QodoResult(q["status"], q.get("operation_id", ""), [{}] * q.get("count", 0),
                                        error=q.get("error", ""), still_open=q.get("still_open", 0)))


def _prove_and_review(ctx, st) -> None:
    """Everything Python checks after the session, then the commit, the live check and the review message."""
    f, repo, run = st.fix, _repo(ctx, st), ctx.run_proc
    path, p2 = Path(f["worktree"]), ctx.cfg.phase2
    changes = _retry(lambda: gitops.stage_changes(run, path, f["base_sha"]))
    if not changes:
        return _failed(ctx, st, "The session changed nothing.")
    problems = gitops.size_problems(changes, max_files=p2.max_files, max_lines=p2.max_lines, guarded=repo.guarded,
                                    waived=f.get("waived", []))
    if problems:
        listed = "\n".join(f"• {t}" for _, t in problems)
        return _failed(ctx, st, f"I stopped because:\n{listed}\nA `change:` reply lets the fix go on with exactly these.",
                       offered=[k for k, _ in problems])
    tests = gitops.test_files(changes, repo.test_globs, path)
    proof = _retry(lambda: gitops.red_green(run, ctx.cfg.repo_path(st.repo), path, st.key, f["base_sha"], tests,
                                            repo.test_one, repo.install))
    if not proof.ok:
        return _failed(ctx, st, f"The red to green proof failed: {proof.error}.\n```{(proof.red_out + chr(10) + proof.green_out)[-700:]}```")
    checks = []
    for label, argv in repo.checks:
        res = gitops.run_cmd(run, path, argv)
        checks.append((label, res.ok, res.out))
        if not res.ok:
            return _failed(ctx, st, f"`{' '.join(argv)}` failed.\n```{res.out[-900:]}```")
    f["check_spec"] = fix.check_spec(repo.check_kind, st.key)
    error = _check_file_error(ctx, st, repo)
    if error:
        return _failed(ctx, st, error)
    title = fix.mr_title(st.key, st.summary)
    # stage_changes ran `git add -A`: commit only what is new; a branch head that moved on its own is taken as it is
    sha = gitops.commit(run, path, title) if gitops.has_staged(run, path) else gitops.head_sha(run, path)
    f["commit_sha"], f["stage"] = sha, "committed"
    ctx.store.save(st)
    evidence = ""
    if repo.check_kind == "frontend" and repo.local_run:
        local = _local_check(ctx, st, repo, sha)
        evidence = _evidence(local.evidence)
        if not local.ok:
            return _failed(ctx, st, f"The live check on localhost failed: {local.error}.\n```{local.tail[-900:]}```\n{evidence}")
    names = ", ".join(tests)
    proof_out = f"at base: {proof.red_out[-250:]}\nwith the fix: {proof.green_out[-250:]}"
    summary = f.get("summary") or []
    desc = fix.mr_description(st.key, summary, [f"`{c.path}` (+{c.added} -{c.deleted})" for c in changes], names,
                              "Red at the base commit, green with the fix.", checks, f["check_spec"], evidence, ctx.url(st.key))
    f.update(reviewed_sha=sha, mr_title=title, mr_description=desc, tests=tests, offered=[])
    st.step = "mr_review_pending"
    _ask(ctx, st, fix.review_text(st.key, commit=sha, branch=f["branch"], changes=changes, summary=summary, tests=names,
                                  proof_out=proof_out, checks=checks, check_spec=f["check_spec"], evidence=evidence,
                                  title=st.summary, description=desc, dry_run=ctx.dry_run))
    ctx.store.save(st)
    _qodo_start(ctx, st, path, sha)
    st.log(f"fix ready for review ({sha[:8]})", ctx.now)


def _check_file_error(ctx, st, repo) -> str | None:
    f = st.fix
    if repo.check_kind == "":
        return None
    file = fix.check_file(_canary_root(ctx), st.key)
    if not file.is_file():
        return f"The session did not write the ticket check ({file.name})."
    if repo.check_kind == "backend":
        err = fix.compile_error(file)
        return f"The backend check does not compile: {err}" if err else None
    return None


def step_fix_failed(ctx, st) -> None:
    r = _r()
    decision = r._poll_thread(ctx, st, _thread(st), r.FIX_FAILED_WAIT)
    if decision is None:
        return
    st.log(f'user replied "{decision.text}" to a failed fix', ctx.now)
    with _using(st, decision.ts):
        if decision.action == "approve":      # there is nothing to approve: the fix is not ready
            st.gate1["hinted_ts"] = decision.ts
            _say(ctx, st, r.FIX_FAILED_WAIT.hint)
        elif decision.action == "skip":
            _skip(ctx, st)
        elif decision.action == "change":
            _rework(ctx, st, decision.note)


def _rework(ctx, st, note: str) -> None:
    f = st.fix
    if _r()._data_change_in_reply(ctx, st, note, _thread(st)):
        return
    f["waived"] = sorted({*f.get("waived", []), *f.get("offered", [])})   # the person saw exactly these and said go on
    f["note"] = note
    f["stage"] = "worktree" if f.get("worktree") else ""
    st.step = "fixing"
    step_fixing(ctx, st)


# --- the review: approve pushes, opens the draft MR and hands over to Phase 3 ---

def step_mr_review_pending(ctx, st) -> None:
    r = _r()
    _qodo_collect(ctx, st)
    decision = r._poll_thread(ctx, st, _thread(st), r.MR_REVIEW_WAIT)
    if decision is None:
        return
    st.log(f'user replied "{decision.text}" to the fix review', ctx.now)
    with _using(st, decision.ts):
        if decision.action == "skip":
            _skip(ctx, st)
        elif decision.action == "change":
            _rework(ctx, st, decision.note)
        else:
            _approve(ctx, st)


def _stage_backend_check(ctx, st) -> None:
    """The session wrote the backend check outside the canary's checks folder; Phase 3 runs `backend:<module>`."""
    f = st.fix
    if not (f.get("check_spec") or "").startswith("backend:"):
        return
    dest = _canary_root(ctx) / "Backend_Test" / "checks" / f"{f['check_spec'].split(':', 1)[1]}.py"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(fix.check_file(_canary_root(ctx), st.key), dest)
    f["staged_check"] = str(dest)


def _approve(ctx, st) -> None:
    f, repo, run, thread = st.fix, _repo(ctx, st), ctx.run_proc, _thread(st)
    path = Path(f["worktree"])
    if ctx.reassigned(st, thread, "push or open the MR")[0]:
        return
    head = gitops.head_sha(run, path)
    if head != f.get("reviewed_sha") or not gitops.is_clean(run, path):
        ctx.dm(f"The branch is not what you reviewed (reviewed {f.get('reviewed_sha', '')[:8]}, now {head[:8]}"
               f"{'' if gitops.is_clean(run, path) else ', with uncommitted changes'}), so I did not push. "
               f"Here is a fresh review.", thread)
        try:
            _prove_and_review(ctx, st)
        except NeedsYou as e:
            st.step = "needs_you"
            _say(ctx, st, f":warning: {str(e)[:500]}")
        return
    if ctx.dry_run:
        st.step = "mr_dry_run_done"
        ctx.dm(f"Approved, but this is a dry run: nothing was pushed and no MR was opened. The MR I would open is "
               f"`{gitops.draft_title(f['mr_title'])}` from `{f['branch']}` into `{repo.default_branch}` in "
               f"`{repo.project}` (shown above).", thread)
        return
    _stage_backend_check(ctx, st)
    try:
        gitops.push(run, path, f["branch"], f["reviewed_sha"])
    except gitops.GitopsError as e:
        st.step = "needs_you"
        _say(ctx, st, f":warning: {str(e)[:500]} The worktree is at {path}. I stopped; I never force a push.")
        return
    mr = _open_mr(ctx, st, repo)
    if mr is None:
        return
    f["mr"] = mr
    url = mr.get("web_url", "")
    if st.repo in ctx.cfg.validation.projects and f.get("check_spec"):
        where = "the staging web app" if st.repo == "hydra" else "preview and staging"
        _say(ctx, st, f"Pushed and opened the draft MR: {url}. I'll check it on {where} with "
                      f"`{f['check_spec']}` (Phase 3).")
        _r()._start_watch(st, ctx.now, check=f["check_spec"], repo=st.repo)
    else:
        st.step = "mr_open"
        _say(ctx, st, f"Pushed and opened the draft MR: {url}. There is no preview or staging check for `{st.repo}`, so "
                      f"I stop here. Review it as usual; I never mark it ready or merge it.")


def _open_mr(ctx, st, repo) -> dict | None:
    f = st.fix
    # read-only: a retry never opens a second MR, but only OUR branch's MR is ours to reuse
    mine = gitlab.find_mr(ctx.gitlab_api, repo.project, st.key, source_branch=f["branch"])
    if mine and mine.get("state") == "opened":
        return {"iid": mine["iid"], "web_url": mine["web_url"]}
    other = gitlab.find_mr(ctx.gitlab_api, repo.project, st.key)
    if other and other.get("state") == "opened" and other.get("source_branch") != f["branch"]:
        _say(ctx, st, f"Note: there is another open MR for {st.key} on a different branch: {other.get('web_url')}. "
                      f"I did not touch it; I open my own draft MR from `{f['branch']}`.")
    try:
        return gitops.create_mr(ctx.run_proc, f["worktree"], repo.project, f["branch"], repo.default_branch,
                                f["mr_title"], (f["mr_description"] + "\n\n" + _qodo_mr_line(st)).strip())
    except gitops.NotDraft as e:
        f["mr"] = e.mr
        st.step = "needs_you"
        _say(ctx, st, f":warning: GitLab did not mark {e.mr.get('web_url')} as a draft. Please mark it as draft or close "
                      f"it by hand; I did not go on.")
    except gitops.GitopsError as e:
        st.step = "needs_you"
        _say(ctx, st, f":warning: The branch is pushed but the MR was not opened: {str(e)[:400]} Worktree: {f['worktree']}.")
    return None


# --- after Phase 3 `validated`: the canary promotion and the cleanup ---

def _staging_passed(st) -> bool:
    return phase3._passed((st.watch.get("verdict") or {}).get("staging"))


def _canary_worktree(ctx, st) -> Path:
    root = _canary_root(ctx)
    return root.parent / f"{root.name}-worktrees" / f"cdo-{st.key}-canary"


def _unstage_check(st) -> None:
    """The backend check copied into the canary's checks/ folder (untracked there) goes when Phase 3 is done."""
    staged = st.fix.pop("staged_check", None)
    if staged and Path(staged).name.startswith("cdo_fix_"):
        Path(staged).unlink(missing_ok=True)


def cleanup(ctx, st) -> list[str]:
    """Remove this ticket's worktrees (fix and canary). Never the main checkout, never a remote branch."""
    f, removed = st.fix, []
    if f.get("worktree") and not f.get("worktree_removed"):
        gitops.remove_worktree(ctx.run_proc, ctx.cfg.repo_path(st.repo), Path(f["worktree"]), st.key)
        f["worktree_removed"] = True
        removed.append(f["worktree"])
    if st.step not in phase3.STEPS:    # Phase 3 still needs the backend check while it watches
        _unstage_check(st)
    c = f.get("canary") or {}
    if c.get("worktree") and not c.get("worktree_removed"):
        gitops.remove_worktree(ctx.run_proc, _canary_root(ctx), Path(c["worktree"]), st.key)
        c["worktree_removed"] = True
        removed.append(c["worktree"])
    return removed


def step_validated(ctx, st) -> None:
    """Phase 3 finished. Only a ticket Phase 2 opened an MR for is touched: its worktree goes, and a PASSED staging
    report leads to the canary promotion. `skip` also lands in `validated`, hence the PASSED check."""
    f, p2 = st.fix, ctx.cfg.phase2
    if not f.get("mr") or f.get("closed"):
        return
    try:
        _unstage_check(st)
        if f.get("worktree") and not f.get("worktree_removed"):
            gitops.remove_worktree(ctx.run_proc, ctx.cfg.repo_path(st.repo), Path(f["worktree"]), st.key)
            f["worktree_removed"] = True
    except gitops.GitopsError as e:
        ctx.say(f"{st.key}: could not remove the fix worktree: {e}")
    if not _staging_passed(st):
        reason = "there is no PASSED staging report"
    elif not p2.canary_project or not _canary_root(ctx).is_dir():
        reason = "no canary project is configured (phase2.canary.project)"
    else:
        if _r()._band(ctx) in ("no_new_investigations", "blocked"):
            ctx.say(f"{st.key}: budget band {_r()._band(ctx)}, the canary promotion waits")
            return
        _promote(ctx, st)
        return
    f["closed"], st.step = True, "done"
    ctx.dm(f"Validation finished and {reason}, so there is no canary MR for {st.key}.", _thread(st))


def _assert_no_key(key: str, *texts: str) -> None:
    for t in texts:
        if key.lower() in (t or "").lower():
            raise RuntimeError(f"the canary MR text would name {key}; refusing")


def _promote(ctx, st, note: str | None = None) -> None:
    r, f, run = _r(), st.fix, ctx.run_proc
    root, path = _canary_root(ctx), _canary_worktree(ctx, st)
    c = f.setdefault("canary", {})
    branch = fix.canary_branch(st.key)
    base, _ = _retry(lambda: gitops.create_worktree(run, root, path, branch, ctx.cfg.phase2.canary_branch))
    c.update(worktree=str(path), branch=branch, base_sha=c.get("base_sha") or base)
    skill = ctx.cfg.phase2.skills.get("canary")
    check = fix.check_file(root, st.key)   # tmp-artifacts is git-ignored: it is not in the worktree, only in the canary checkout
    prompt = fix.canary_prompt(st.key, f.get("check_spec") or "", check, f.get("summary") or [], path, skill, note)
    r._ask_claude(ctx, "canary_promote", st.key, prompt, path, tools=fix.canary_tools(path, ctx.cfg.connectors),
                  deny=fix.fix_denied(ctx.cfg.connectors, root),
                  add_dirs=[*investigate.add_dirs(ctx.cfg), root, *([skill.parent] if skill else [])], st=st)
    c.update(reviewed_sha="", commit_sha="")      # only now: a queued or failed call keeps the earlier review
    found = fix.read_canary_result(path, st.key)
    (path / "canary_result.json").unlink(missing_ok=True)       # never committed
    if found is None:
        raise RuntimeError("the canary promotion ended without canary_result.json")
    durable, summary = found
    changes = gitops.stage_changes(run, path, c["base_sha"]) if durable else []
    if not changes:
        why = "the session changed nothing" if durable else "the fixed behaviour is not a durable messaging workflow"
        _close_canary(ctx, st, f"No canary MR for {st.key}: {why}. Nothing was pushed.")
        return
    if gitops.staged_mentions(run, path, c["base_sha"], st.key):
        st.step = "canary_review_pending"
        _ask(ctx, st, f":x: *{st.key}* the canary change names the real ticket key in its files, and the canary must not. "
                      f"I did not commit it. Reply `change: <what to change>` and I'll redo it without the key, or `skip`.")
        return
    sha = gitops.commit(run, path, fix.canary_commit_message()) if gitops.has_staged(run, path) else gitops.head_sha(run, path)
    title, desc = fix.canary_title(), fix.canary_description(summary, st.key)
    _assert_no_key(st.key, branch, title, desc, fix.canary_commit_message())
    c.update(commit_sha=sha, reviewed_sha=sha, summary=summary)
    st.step = "canary_review_pending"
    files = "\n".join(f"• `{x.path}` (+{x.added} -{x.deleted})" for x in changes)
    _ask(ctx, st, f":bookmark_tabs: *{st.key}* the fix is validated on staging. I can add it to the canary as a permanent "
                  f"scenario (commit `{sha[:8]}` on `{branch}`, nothing pushed yet).\n*Files*\n{files}\n{summary}\n"
                  f"*Draft MR* — title: {title} (it names only {fix.CANARY_KEY}, never the ticket)\n"
                  f"Reply `approve` to push and open the draft canary MR, `change: <what to change>` to rework it, or "
                  f"`skip` for no canary MR.")


def _close_canary(ctx, st, text: str, step: str = "done") -> None:
    st.fix["closed"], st.step = True, step
    try:
        cleanup(ctx, st)
    except gitops.GitopsError as e:
        ctx.say(f"{st.key}: could not remove a worktree: {e}")
    ctx.dm(text, _thread(st))


def step_canary_review_pending(ctx, st) -> None:
    r = _r()
    decision = r._poll_thread(ctx, st, _thread(st), r.CANARY_WAIT)
    if decision is None:
        return
    st.log(f'user replied "{decision.text}" to the canary review', ctx.now)
    with _using(st, decision.ts):
        if decision.action == "skip":
            _close_canary(ctx, st, "OK, no canary MR.")
        elif decision.action == "change":
            if not r._data_change_in_reply(ctx, st, decision.note, _thread(st)):
                _promote(ctx, st, decision.note)
        else:
            _approve_canary(ctx, st)


def _approve_canary(ctx, st) -> None:
    f, c, run, thread = st.fix, st.fix["canary"], ctx.run_proc, _thread(st)
    path = Path(c["worktree"])
    if not c.get("reviewed_sha"):
        ctx.dm("There is nothing to open: the last attempt was not committed. Reply `change: <what to change>` or `skip`.", thread)
        return
    if gitops.head_sha(run, path) != c["reviewed_sha"] or not gitops.is_clean(run, path):
        ctx.dm("The canary branch is not what you reviewed, so I did not push. Reply `change: <what to change>` to "
               "redo it, or `skip`.", thread)
        return
    title, desc = fix.canary_title(), fix.canary_description(c.get("summary", ""), st.key)
    _assert_no_key(st.key, c["branch"], title, desc)
    if ctx.dry_run:
        _close_canary(ctx, st, f"Approved, but this is a dry run: no push. The canary MR would be `{gitops.draft_title(title)}` "
                               f"from `{c['branch']}` in `{ctx.cfg.phase2.canary_project}`.")
        return
    try:
        gitops.push(run, path, c["branch"], c["reviewed_sha"])
        mr = gitops.create_mr(run, path, ctx.cfg.phase2.canary_project, c["branch"], ctx.cfg.phase2.canary_branch, title, desc)
    except gitops.GitopsError as e:
        st.step = "needs_you"
        _say(ctx, st, f":warning: The canary MR was not opened: {str(e)[:500]} I stopped; I never force a push.")
        return
    c["mr"] = mr
    _close_canary(ctx, st, f"Pushed and opened the draft canary MR: {mr.get('web_url', '')}", step="canary_mr_open")


def step_skipped(ctx, st) -> None:
    """A skipped fix keeps its worktree for phase2.keep_days, then it goes (`cleanup <KEY>` removes it at once)."""
    f = st.fix
    if not f.get("worktree") or f.get("worktree_removed") or not f.get("skipped_at"):
        return
    if ctx.now - datetime.fromisoformat(f["skipped_at"]) < timedelta(days=ctx.cfg.phase2.keep_days):
        return
    try:
        cleanup(ctx, st)
        st.log("skipped fix: worktree removed after the keep time", ctx.now)
    except gitops.GitopsError as e:
        ctx.say(f"{st.key}: could not remove the skipped fix worktree: {e}")


STEPS = {"fix_plan_pending": step_fix_plan_pending, "fixing": step_fixing, "fix_failed": step_fix_failed,
         "mr_review_pending": step_mr_review_pending, "canary_review_pending": step_canary_review_pending,
         "validated": step_validated, "skipped_by_user": step_skipped}
