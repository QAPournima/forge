"""Run the person's canary check against a target, and the canary's own report tool. No Claude calls."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

_SPEC = re.compile(r"^(frontend):([A-Za-z0-9_./-]+\.py)$|^(backend):([A-Za-z0-9_.]+)$")


def parse_check(spec: str) -> tuple[str, str]:
    m = _SPEC.match((spec or "").strip())
    if not m or ".." in spec or spec.split(":", 1)[1].startswith("/"):
        raise ValueError(f"check must be frontend:<path.py> or backend:<module>, got {spec!r}")
    return ("frontend", m.group(2)) if m.group(1) else ("backend", m.group(4))


@dataclass
class CheckRun:
    results: Path | None
    code: int
    tail: str

    @property
    def ok(self) -> bool:
        return self.results is not None and self.code == 0


def _python(canary_root: Path) -> str:
    return str(Path(canary_root) / ".venv" / "bin" / "python")


def run_check(spec: str, *, canary_root, stage: str, base_url: str, out_dir, mr_url: str, build: str,
              timeout_s: int, run=subprocess.run) -> CheckRun:
    kind, target = parse_check(spec)
    root, out = Path(canary_root), Path(out_dir)
    if kind == "frontend":
        cmd, cwd = [_python(root), str(root / target)], str(root)
    else:
        cmd, cwd = [_python(root), "-m", f"checks.{target}"], str(root / "Backend_Test")
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").unlink(missing_ok=True)  # only this run's results count
    env = {**os.environ, "CANARY_STAGE": stage, "CANARY_BASE_URL": base_url, "CANARY_OUT_DIR": str(out),
           "CANARY_MR_URL": mr_url, "CANARY_BUILD": build}
    try:
        r = run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return CheckRun(None, -1, f"timed out after {timeout_s // 60 or 1} min")
    tail = "\n".join(((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-15:])
    results = out / "results.json"
    return CheckRun(results if results.is_file() else None, r.returncode, tail)


def draft_report(results: Path, *, canary_root, run=subprocess.run) -> tuple[str, str]:
    root = Path(canary_root)
    try:
        r = run([_python(root), "scripts/post_validation.py", str(results)], cwd=str(root), capture_output=True,
                text=True, timeout=300)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("post_validation draft timed out after 5 min") from e
    preview = Path(results).parent / "jira_comment_preview.md"
    if r.returncode != 0 or not preview.is_file():
        raise RuntimeError(f"post_validation draft failed: {((r.stdout or '') + (r.stderr or ''))[-300:]}")
    text = preview.read_text()
    first = (text.strip().splitlines() or [""])[0]
    return text, first.lstrip("# ").strip()  # the preview starts with a heading: "# Validation PASSED ✅"


def approval_line(ticket: str, stage: str, run_folder: str, approved_text: str, today: str,
                  setting: str | None = None) -> str:
    """The line the canary's guard requires. A post made by a per-step setting names the setting; it never
    claims the person said something."""
    head = f"APPROVED-POST {ticket} {stage} {run_folder}"
    if setting:
        return f"{head} -- setting {' '.join(setting.split())} ({today})"
    words = " ".join(approved_text.split()).replace('"', "'")
    return f'{head} -- user said "{words}" ({today})'


def post_report(results: Path, *, ticket: str, stage: str, approved_text: str, today: str, canary_root,
                setting: str | None = None, run=subprocess.run) -> str:
    """Record the approval where the canary's guard looks for it, then post through the canary's tool.
    `setting` is the per-step setting for an automatic post; otherwise approved_text is the person's words."""
    if not setting and not (approved_text or "").strip():
        raise ValueError("an approval needs the person's words or the setting that allowed the post")
    results = Path(results)
    stage_folder = results.parent.parent
    with open(stage_folder / "progress.md", "a") as fh:
        fh.write(approval_line(ticket, stage, results.parent.name, approved_text, today, setting) + "\n")
    root = Path(canary_root)
    try:
        r = run([_python(root), "scripts/post_validation.py", str(results), "--post"], cwd=str(root),
                capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("post_validation --post timed out: the post outcome is unknown; check the ticket in "
                           "Jira before retrying") from e
    if r.returncode != 0:
        raise RuntimeError(f"post_validation --post failed: {((r.stdout or '') + (r.stderr or ''))[-300:]}")
    m = re.search(r"https://\S+focusedCommentId=\d+", r.stdout or "")
    return m.group(0) if m else ""


ONEOFF_DIR = "tmp-artifacts/cdo-tasks"  # git-ignored in the canary


def stage_oneoff(script, expected_sha: str, *, canary_root, task_id: str) -> str:
    """Copy the approved one-off check into the canary (so it runs with the canary's Python and imports) and
    return its check spec. Refuses a script that changed after the person was shown it."""
    data = Path(script).read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha:
        raise ValueError("the one-off check changed after it was shown")
    if not re.fullmatch(r"T-\d{8}-\d+", task_id):
        raise ValueError(f"not a task id: {task_id!r}")
    rel = f"{ONEOFF_DIR}/{task_id}/check_{expected_sha[:12]}.py"
    dest = Path(canary_root) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return f"frontend:{rel}"
