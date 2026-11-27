"""Write a backend check's results in the shared results.json format.

Frontend_Test's post_validation CLI turns this file into the
Jira comment (verdict line, AC table, findings, disclaimer, footer). The
file is the contract between the two projects -- nothing here imports
frontend_test, keeping this project's no-cross-project-import rule.

Evidence for backend checks is text (request/response excerpts), not
screenshots or video:
    {"kind": "text", "caption": "Webhook payload", "text": "{...}"}
"""

import datetime
import json
import os
from pathlib import Path

_STATUSES = ("pass", "fail", "partial", "blocked")
_STAGES = ("local", "preview", "staging")


def env_target(default_stage="local", default_dir="."):
    """Where and what to check, from CANARY_* variables (set by the cdo agent); defaults for a hand run."""
    return {
        "stage": os.environ.get("CANARY_STAGE", default_stage),
        "out_dir": os.environ.get("CANARY_OUT_DIR") or default_dir,
        "base_url": os.environ.get("CANARY_BASE_URL", ""),
        "mr_url": os.environ.get("CANARY_MR_URL", ""),
        "build": os.environ.get("CANARY_BUILD", ""),
    }


def ac(ac_id, title, status, actual, evidence=(), *, steps=(), expected="", preconditions=""):
    """steps/expected/preconditions tell a reader how to reproduce it; steps and
    expected are required when the AC failed (post_validation rejects it otherwise)."""
    if status not in _STATUSES:
        raise ValueError(f"unknown status {status!r}")
    if status == "fail" and not ([s for s in steps if s.strip()] and expected.strip()):
        raise ValueError(f"failed AC {ac_id!r} needs steps to reproduce and an expected result")
    return {"ac_id": ac_id, "title": title, "status": status, "actual": actual, "evidence": list(evidence),
            "steps": list(steps), "expected": expected, "preconditions": preconditions}


def text_evidence(caption, text):
    return {"path": "", "caption": caption, "kind": "text", "text": text}


def write_results(path, *, ticket_key, ticket_title, stage, build, date, acs, findings=(), probes=(), mr_url=""):
    """findings: dicts with severity/title/where/steps/expected/actual/why/fix/evidence.
    probes: dicts with title/status/detail."""
    if stage not in _STAGES:
        raise ValueError(f"unknown stage {stage!r}")
    if not acs:
        raise ValueError("a validation report needs at least one acceptance criterion result")
    data = {
        "ticket_key": ticket_key, "ticket_title": ticket_title, "stage": stage, "app": "backend",
        "build": build, "tested_on": "API", "date": date, "acs": list(acs),
        "findings": list(findings), "probes": list(probes), "videos": [], "mr_url": mr_url,
    }
    with open(path, "w") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    return data


def check_backend_target():
    """The rerun target, refused before anything is sent: backend checks only use the staging configuration."""
    target = env_target(default_stage="staging")
    if target["stage"] not in ("staging", "local"):
        raise ValueError("backend checks run against staging only")
    return target


def write_check_result(*, ticket_key, ticket_title, acs, findings=(), probes=(), today=None):
    """Write results.json into CANARY_OUT_DIR for an automatic rerun and return its path; None on a hand run (variable unset).
    Backend checks only run against the staging configuration, so a preview stage is refused."""
    if not os.environ.get("CANARY_OUT_DIR"):
        return None
    target = check_backend_target()
    out_dir = Path(target["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "results.json"
    write_results(
        path, ticket_key=ticket_key, ticket_title=ticket_title, stage=target["stage"], build=target["build"],
        date=today or datetime.date.today().isoformat(), acs=acs, findings=findings, probes=probes,
        mr_url=target["mr_url"],
    )
    return path
