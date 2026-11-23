"""Local Qodo review of a Phase 2 fix worktree, run before the review message.

Read-only: it never touches git or GitLab. The qodo CLI is started through the same injected process runner as
gitops (`ctx.run_proc`), so tests never start a real process. A failed or slow review is reported as "did not run",
never as a clean review, and never fails the fix.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from cdo_agent import gitops

CALL_TIMEOUT_S = 120      # most one submit or one status call may take


@dataclass
class QodoResult:
    status: str = "disabled"            # done | failed | timeout | running | disabled
    operation_id: str = ""
    findings: list = field(default_factory=list)   # {title, category, action_level, file, line, description}
    coverage_complete: bool | None = None
    error: str = ""
    still_open: int = 0                 # earlier findings not resolved or dismissed (a re-review lists only new ones)


def build_context(key: str, plan: str, summary, ticket_url: str) -> dict:
    """What the reviewer is told about the fix: the plan's root cause, what the session did, the ticket."""
    bullets = [str(b)[:300] for b in (summary or [])][:8]
    text = (plan or "").strip() or "; ".join(bullets)
    return {"summary": text[:600], "decisions": bullets, "context_refs": [{"kind": "ticket", "url": ticket_url}]}


def _json_lines(text: str):
    """Every stdout line that parses as a JSON object, last first."""
    for line in reversed((text or "").splitlines()):
        try:
            data = json.loads(line.strip())
        except ValueError:
            continue
        if isinstance(data, dict):
            yield data


def _last_json(text: str, need: str = "") -> dict | None:
    for data in _json_lines(text):
        if not need or data.get(need):
            return data
    return None


def _whole_json(text: str) -> dict | None:
    """The status JSON may be pretty-printed over many lines: try the whole text, then single lines."""
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    return _last_json(text)


def _parse_findings(data: dict) -> tuple[list, bool | None]:
    body = data.get("result") if isinstance(data.get("result"), dict) else data
    out = []
    for raw in body.get("findings") or []:
        if not isinstance(raw, dict):
            continue
        ref = raw.get("diff_reference") if isinstance(raw.get("diff_reference"), dict) else {}
        out.append({"title": str(raw.get("title") or raw.get("summary") or "(no title)"),
                    "category": str(raw.get("category") or ""), "action_level": str(raw.get("action_level") or ""),
                    "file": str(ref.get("file_path") or ""), "line": ref.get("start_line"),
                    "description": str(raw.get("description") or "")[:240]})
    cov = body.get("coverage_complete")
    if not isinstance(cov, bool):  # the CLI puts it in meta.coverage.complete
        cov = ((body.get("meta") or {}).get("coverage") or {}).get("complete")
    return out, cov if isinstance(cov, bool) else None


def _still_open(data: dict) -> int:
    body = data.get("result") if isinstance(data.get("result"), dict) else data
    open_ = (body.get("finding_state") or {}).get("still_open")
    return len(open_) if isinstance(open_, list) else 0


def _err(r) -> str:
    return ((r.stdout or "") + (r.stderr or "")).strip()[-300:]


def submit(run, worktree, base_sha: str, context: dict, binary, *, artifacts_dir) -> tuple[str, str]:
    """Start an async review of the worktree against base_sha: (operation_id, "") or ("", error). Does not wait."""
    art = Path(artifacts_dir)
    art.mkdir(parents=True, exist_ok=True)
    ctx_file = art / "qodo_context.json"          # outside the worktree: never part of the reviewed diff
    ctx_file.write_text(json.dumps(context))
    r = gitops._raw(run, worktree, [str(binary), "review", "--base", base_sha, "--context-file", ctx_file, "--async",
                                    "--json"], CALL_TIMEOUT_S)
    sub = _last_json(r.stdout, "operation_id") if r.returncode == 0 else None
    if sub is None:
        return "", (_err(r) or "no operation id in the output")[:300]
    return str(sub["operation_id"]), ""


def collect(run, worktree, binary, operation_id: str) -> QodoResult:
    """One status call: running (exit 2), done (exit 0, findings parsed) or failed (anything else)."""
    r = gitops._raw(run, worktree, [str(binary), "review", "status", operation_id, "--json"], CALL_TIMEOUT_S)
    if r.returncode == 2:
        return QodoResult("running", operation_id)
    if r.returncode != 0:
        return QodoResult("failed", operation_id, error=_err(r) or f"exit {r.returncode}")
    data = _whole_json(r.stdout)
    if data is None:
        return QodoResult("failed", operation_id, error="the status output was not JSON")
    findings, cov = _parse_findings(data)
    return QodoResult("done", operation_id, findings, cov, still_open=_still_open(data))


def _where(f: dict) -> str:
    if not f["file"]:
        return ""
    return f" — `{f['file']}:{f['line']}`" if f["line"] is not None else f" — `{f['file']}`"


def review_section(res: QodoResult) -> str:
    if res.status in ("disabled", "running"):
        return ""
    if res.status == "timeout":
        return f"*Local Qodo review {res.error}.* This is not a clean review."
    if res.status != "done":
        return f"*Local Qodo review did not run*: {res.error or res.status}. This is not a clean review."
    cov = {True: "coverage complete", False: "coverage incomplete"}.get(res.coverage_complete, "coverage unknown")
    earlier = (f" {res.still_open} earlier finding{'s' if res.still_open != 1 else ''} still open (not marked fixed or "
               "dismissed in Qodo).") if res.still_open else ""
    if not res.findings:
        return f"*Local Qodo review*: no new findings ({cov}).{earlier}"
    n = len(res.findings)
    bullets = "\n".join(f"• [{f['category']}] {f['title']}{_where(f)} — {f['description']}" for f in res.findings)
    return f"*Local Qodo review*: {n} finding{'s' if n != 1 else ''} ({cov}).{earlier}\n{bullets}"


def mr_line(res: QodoResult) -> str:
    if res.status == "disabled":
        return ""
    if res.status == "running":
        return "Local Qodo review (before push): still running at push."
    if res.status != "done":
        return f"Local Qodo review (before push): did not run ({res.error or res.status})."
    n = len(res.findings)
    found = "no new findings" if not n else f"{n} finding" + ("s" if n != 1 else "")
    return f"Local Qodo review (before push): {found}" + (f", {res.still_open} earlier still open." if res.still_open else ".")
