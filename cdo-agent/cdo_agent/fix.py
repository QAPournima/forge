"""Phase 2 text and rules: the fix plan and fix session prompts, the tool allow and deny lists, the plan and
result files, and the Slack texts. Pure helpers; the steps are in phase2.py and every git or GitLab write is in gitops.py."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from cdo_agent import investigate
from cdo_agent.investigate import DATA_RULE

ARTIFACTS = "tmp-artifacts/cdo-fix"          # in the Frontend Test (git-ignored): the ticket check and the session's result
RISKS = ("db_migration", "auth", "data_change")   # a plan that lists one of these gets the Opus pass (fix_deep)
FIX_SKILL = Path(__file__).resolve().parents[1] / "skills" / "fix-ticket" / "SKILL.md"
CANARY_KEY = "MES-000"                       # canary MRs never name the real ticket
_JIRA_KEY = re.compile(r"(?<![A-Za-z0-9])[A-Z][A-Z0-9]+-\d+(?![A-Za-z0-9])")
_GIT_BLOCKED = ("commit", "push", "checkout", "reset", "stash", "rebase", "merge", "cherry-pick", "switch", "restore",
                "clean", "branch", "tag", "worktree", "remote", "config", "apply", "am", "revert", "add")


# --- where things are ---

def artifacts_dir(canary_root, key: str) -> Path:
    return Path(canary_root) / ARTIFACTS / key


def check_id(key: str) -> str:
    """The ticket key as an identifier (MES-1234 -> mes_1234): backend check modules cannot contain `-`."""
    return re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")


def check_file(canary_root, key: str) -> Path:
    return artifacts_dir(canary_root, key) / f"check_{check_id(key)}.py"


def check_spec(kind: str, key: str) -> str | None:
    """The spec Phase 3 runs: frontend:<path in the canary> or backend:<module>."""
    if kind == "frontend":
        return f"frontend:{ARTIFACTS}/{key}/check_{check_id(key)}.py"
    if kind == "backend":
        return f"backend:cdo_fix_{check_id(key)}"
    return None


def skill_path(cfg, repo: str) -> Path | None:
    return cfg.phase2.skills.get(repo) or (cfg.phase2.skills.get("hydra") if repo == "hydra" else None)


# --- tools ---

def _edit(path) -> str:
    return f"Edit(/{Path(path).resolve()}/**)"          # "//" = absolute path


def _bash(prefix: str) -> tuple[str, str]:
    return f"Bash({prefix}:*)", f"Bash(rtk {prefix}:*)"   # the rtk hook may rewrite a command


def plan_tools(state_dir, connectors: dict) -> tuple[str, ...]:
    return investigate.tools_for(state_dir, connectors)


def fix_tools(worktree, artifacts, repo, canary_root, connectors: dict) -> tuple[str, ...]:
    """Read tools as in an investigation, writes only in the worktree and the ticket's artifacts folder, and a narrow
    Bash list: the repo's own test, lint and typecheck commands, `git diff` and `git status`, and (frontend) the ticket
    check against localhost."""
    tools = list(investigate.read_tools(connectors))
    tools += [_edit(worktree), _edit(artifacts)]
    prefixes = [" ".join(argv) for _, argv in repo.checks]
    if repo.test_one:
        prefixes.append(" ".join(repo.test_one[:repo.test_one.index("{files}")]))
    for p in (*prefixes, "git diff", "git status"):
        tools += _bash(p)
    if repo.check_kind == "frontend":
        py = Path(canary_root) / ".venv" / "bin" / "python"
        tools.append(f"Bash(CANARY_STAGE=local CANARY_BASE_URL=http://localhost:* {py} {Path(artifacts)}/*)")
    return tuple(dict.fromkeys(tools))


def canary_tools(worktree, connectors: dict) -> tuple[str, ...]:
    """The canary promotion session: read tools, writes only in the canary worktree, git diff and status."""
    return (*investigate.read_tools(connectors), _edit(worktree), *_bash("git diff"), *_bash("git status"))


def fix_denied(connectors: dict, canary_root) -> tuple[str, ...]:
    """Wins over any allow rule (and over the person's own settings)."""
    deny = list(investigate.denied_tools(connectors))
    for sub in _GIT_BLOCKED:
        deny += _bash(f"git {sub}")
    deny += ["Bash(git -C *)", "Bash(rtk git -C *)", "Bash(git -c *)", "Bash(git --git-dir*)", "Bash(git --work-tree*)"]
    for g in ("git diff", "git status"):
        deny += [f"Bash({g} --output*)", f"Bash({g} *--output*)", f"Bash(rtk {g} --output*)", f"Bash(rtk {g} *--output*)"]
    for tool in ("curl", "wget"):
        deny += [f"Bash({tool} *)", f"Bash(rtk {tool} *)"]
    deny += [f"Bash({pm} publish*)" for pm in ("npm", "yarn", "pnpm", "yarn npm")]
    root = str(canary_root)
    # With the canary's .env present its tests send real messages: the session never runs them.
    deny += [f"Bash(*{root}*pytest*)", f"Bash(*{root}*runner*)", "Bash(*Frontend_Test*pytest*)",
             "Bash(*Backend_Test*pytest*)", "Bash(*Frontend_Test*runner*)"]
    deny += ["Read(**/.env)", "Read(**/.env.*)"]
    return tuple(dict.fromkeys(deny))


# --- the fix plan ---

@dataclass
class FixPlan:
    text: str
    risks: tuple = ()
    files: tuple = ()


def plan_prompt(key: str, summary: str, repo: str, repo_cfg, state_dir, note: str | None = None,
                skill: Path = FIX_SKILL) -> str:
    change = f"\nThe person reviewed your previous fix plan and asked for this change:\n\"{note}\"\n" if note else ""
    kinds = {"frontend": "the Playwright check that proves the fix live on localhost (a script in the Frontend Test)",
             "backend": "the backend check module that proves the fix on staging after the merge",
             "": "no live check for this repo"}
    return f"""FIX PLAN for ticket {key} ({summary}). Read-only: do not change any code. Your state folder is {state_dir}.
The investigation is in {state_dir}/findings.md (read it first). The fix goes in the repo `{repo}`.
Read {skill} and follow it (you cannot call skills in this session). Write fix_plan.md in {state_dir}: at most
220 words. The live check for this repo is {kinds.get(repo_cfg.check_kind, kinds[''])}.
Then write fix_plan.json as {{"status": "plan", "files": [<paths>], "risks": [<each of these that applies: {", ".join(RISKS)}>]}}.
List a risk only when the fix really touches a database migration, authentication or permissions, or changes data.
{DATA_RULE}
Stop after the two files; never query logs.
{change}"""


def read_plan(state_dir) -> FixPlan | None:
    d = Path(state_dir)
    try:
        data = json.loads((d / "fix_plan.json").read_text())
        text = (d / "fix_plan.md").read_text().strip()
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("status") != "plan" or not text:
        return None
    risks = tuple(r for r in (data.get("risks") or []) if r in RISKS) if isinstance(data.get("risks"), list) else ()
    files = tuple(str(f) for f in data.get("files") or [] if isinstance(f, str)) if isinstance(data.get("files"), list) else ()
    return FixPlan(text, risks, files)


# --- the fix session ---

def fix_prompt(key: str, summary: str, repo: str, repo_cfg, worktree, state_dir, artifacts, canary_root, plan: str,
               skill: Path | None, note: str | None = None) -> str:
    cmds = "\n".join(f"- {label}: {' '.join(argv)}" for label, argv in repo_cfg.checks) or "- (none configured)"
    one = " ".join(repo_cfg.test_one) or "(none)"
    change = (f"\nThe person reviewed the fix and asked for this change (work on top of what is in the worktree):\n"
              f"\"{note}\"\n" if note else "")
    if repo_cfg.check_kind == "frontend":
        live = (f"Live check: write a Playwright check from {Path(canary_root) / 'templates' / 'verify_fix_live_template.py'} "
                f"to {artifacts}/check_{check_id(key)}.py. It reads CANARY_STAGE, CANARY_BASE_URL, CANARY_OUT_DIR and "
                f"CANARY_BUILD and writes results.json with stage, ticket_key, build and passed. The runner starts the app on "
                f"localhost and runs it for you; you may only run it with CANARY_STAGE=local CANARY_BASE_URL=http://localhost:<port>.")
    elif repo_cfg.check_kind == "backend":
        live = (f"Backend check: write a check module to {artifacts}/check_{check_id(key)}.py following the backend "
                f"validation skill. Do not run it: it runs on staging after the merge.")
    else:
        live = "There is no live check for this repo."
    skill_line = (f"Read {skill} for the validation approach (you cannot call skills in this session). Ignore every step "
                  f"of it that posts to an MR, Jira or Slack.\n" if skill else "")
    return f"""FIX ticket {key} ({summary}) in the repo `{repo}`.
You work only in this git worktree (your current directory): {worktree}. You may also write in {artifacts}. Nothing else.
The investigation is in {state_dir}/findings.md; the approved fix plan is below.
Do this:
1. Write a test that fails without the fix, then the smallest fix that makes it pass. Keep the change small and in the repo's style.
2. Run the repo's checks and fix what you broke:
{cmds}
   Run only the new or changed tests with: {one}
   Run these commands exactly as listed, from the worktree (it is already your working directory), with
   no `cd`, pipes, `&&`, redirects or `2>&1`. The output is returned in full.
   If a command is refused, name that command in `why`; do not say all Bash is denied.
3. {live}
4. Write {artifacts}/fix_result.json as {{"status": "done", "summary": [<3-5 short bullets: what changed and why>]}}, or
   {{"status": "blocked", "why": "<what stops you>"}}, then stop.
{skill_line}Rules:
- Do not run git commit, add, push, checkout, reset, stash or rebase. You cannot, and the runner stages and commits.
- Do not run the canary's pytest suite or runner.py, do not call GitLab, Jira or Slack, and do not post any evidence anywhere.
  Evidence (screenshots, video, output) stays in {artifacts}; the runner shows it in the Slack review thread.
- Do not touch CI config, lockfiles, database migrations or authentication and permission code unless the plan says so.
- Production is read-only. Use staging test accounts only. Never write customer data or messages.
{DATA_RULE}
Fix plan:
{plan}
{change}"""


@dataclass
class FixResult:
    status: str                # done | blocked
    summary: tuple = ()
    why: str = ""


def read_result(artifacts) -> FixResult | None:
    try:
        data = json.loads((Path(artifacts) / "fix_result.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("status") not in ("done", "blocked"):
        return None
    summary = data.get("summary")
    bullets = tuple(str(b) for b in summary if isinstance(b, (str, int)))[:5] if isinstance(summary, list) else ()
    return FixResult(data["status"], bullets, str(data.get("why") or ""))


def compile_error(path) -> str | None:
    """None when the file is Python that compiles (the only check Python does on a backend check module)."""
    try:
        compile(Path(path).read_text(), str(path), "exec")
    except (OSError, SyntaxError, ValueError) as e:
        return f"{type(e).__name__}: {e}"
    return None


# --- Slack texts ---

def plan_text(key: str, url: str, summary: str, plan: FixPlan, repo: str) -> str:
    risk = (f"\n:warning: This touches {', '.join(r.replace('_', ' ') for r in plan.risks)}: I'll use the deeper model "
            f"and you should read the plan carefully." if plan.risks else "")
    return (f":hammer_and_wrench: *{key}* — {summary}\n{url}\n*Fix plan* (repo `{repo}`, nothing is changed yet):\n"
            f"{plan.text}{risk}\nReply in the thread with `ok` to write the fix, `change: <what to change>` to adjust "
            f"the plan, or `skip` to leave the fix to you.")


def mr_title(key: str, title: str) -> str:
    return f"{key}: {title}".strip()


def mr_description(key: str, summary, files, tests: str, proof: str, checks, check_spec: str | None, evidence: str,
                   url: str) -> str:
    bullets = "\n".join(f"- {b}" for b in summary) or "- (see the diff)"
    lines = "\n".join(f"- {c}" for c in files) or "-"
    ran = "\n".join(f"- {label}: {'passed' if ok else 'FAILED'}" for label, ok, _ in checks) or "- none"
    return (f"Ticket: {url}\n\n## What changed\n{bullets}\n\n## Files\n{lines}\n\n## Test proof\n"
            f"New tests: {tests}\n{proof}\n{ran}\n\n## Live check\n"
            f"{('Check: `' + check_spec + '`') if check_spec else 'No live check for this repo.'}\n{evidence}\n\n"
            f"Opened as a draft by the CDO agent after the owner approved it in Slack. It never merges.")


def review_text(key: str, *, commit: str, branch: str, changes, summary, tests: str, proof_out: str, checks,
                check_spec: str | None, evidence: str, title: str, description: str, dry_run: bool = False) -> str:
    files = "\n".join(f"• `{c.path}` (+{c.added} -{c.deleted})" for c in changes)
    bullets = "\n".join(f"• {b}" for b in summary) or "• (no summary given)"
    ran = "\n".join(f"{':white_check_mark:' if ok else ':x:'} {label}" for label, ok, _ in checks) or "no checks configured"
    nothing = "\nDry run: this is the MR I would open. Nothing was pushed." if dry_run else ""
    ask = ("Reply `approve` to push and open the draft MR, `change: <what to change>` to rework the fix, or `skip` "
           "to leave it to you (`ok` is only an acknowledgement here).")
    return (f":mag: *{key}* fix ready for your review. Commit `{commit[:8]}` on `{branch}` (nothing pushed yet).\n"
            f"*Files*\n{files}\n*What it does*\n{bullets}\n*Red then green*: {tests}\n```{proof_out[-600:]}```\n"
            f"*Checks*\n{ran}\n*Live check*: {('`' + check_spec + '`') if check_spec else 'none for this repo'}\n{evidence}\n"
            f"*Draft MR* — title: {mr_title(key, title)}\n{description[:1500]}{nothing}\n{ask}")


# --- canary MR: nothing from the ticket or the model may name the real key ---

def scrub(text: str, key: str = "") -> str:
    """Any Jira key in model-written text becomes MES-000 (the real key also in lower case)."""
    text = _JIRA_KEY.sub(CANARY_KEY, text or "")
    return re.sub(re.escape(key), CANARY_KEY, text, flags=re.IGNORECASE) if key else text


def canary_branch(key: str) -> str:
    return f"chore/{CANARY_KEY}-regression-{hashlib.sha1(key.encode()).hexdigest()[:8]}"


def canary_title() -> str:
    return f"{CANARY_KEY}: Add a regression scenario from a fix"


def canary_commit_message() -> str:
    return canary_title()


def canary_description(summary: str, key: str = "") -> str:
    return (f"{CANARY_KEY}\n\n## What\n{scrub(summary, key) or 'A permanent scenario for a behaviour a fix just corrected.'}\n\n"
            f"Opened as a draft by the CDO agent after the owner approved it in Slack. It never merges.")


def canary_prompt(key: str, spec: str, check_file, fix_summary, worktree, skill: Path | None,
                  note: str | None = None) -> str:
    """The real key appears only here, in what the session reads; the session is told never to write it."""
    skill_line = f"Read {skill} and follow it (you cannot call skills in this session).\n" if skill else ""
    change = f"\nThe person asked for this change:\n\"{note}\"\n" if note else ""
    return f"""CANARY PROMOTE for a fixed bug (internal ticket: {key}; never write this key, or any ticket key, anywhere in the canary).
You work only in this git worktree of the Frontend Test (your current directory): {worktree}.
The fix was validated with the check `{spec}`. Its script is at {check_file} (outside your worktree: it is git-ignored in the canary checkout; read it from there). {skill_line}Decide whether the fixed behaviour is a durable messaging workflow.
If it is, turn the check into a permanent scenario in the canary's own style and add its tests. If it is not, change nothing.
Write canary_result.json in {worktree} as {{"durable": true|false, "summary": "<one or two plain sentences>"}} (no ticket key) and stop.
Do not run git commit, add, push, checkout, reset, stash or rebase. Do not run the canary's pytest suite or runner.py.
{DATA_RULE}
What the fix did:
{chr(10).join('- ' + b for b in fix_summary)}
{change}"""


def read_canary_result(worktree, key: str = "") -> tuple[bool, str] | None:
    try:
        data = json.loads((Path(worktree) / "canary_result.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("durable"), bool):
        return None
    return data["durable"], scrub(str(data.get("summary") or ""), key)
