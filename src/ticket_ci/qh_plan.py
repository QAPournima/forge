"""QualityHub validate, plan only: MR links and/or ticket keys in, the AI test plan out as plan.json.

Works for any team's ticket and any GitLab project. QH_JIRA_PROJECTS (comma list) optionally limits the Jira projects.

Runs in the qualityhub-plan CI job (QH_VALIDATE holds the request text). Nothing is run and nothing is posted:
QualityHub reads plan.json from the job artifacts and shows it in the Slack thread.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ticket_ci.budget import STAGE_CAPS, Budget, cap_from_env
from ticket_ci.changes import REPO_ROOT, change_for, ticket_from_issue
from ticket_ci.models import model_for

_MR = re.compile(r"https://ci\.example\.com/([\w.-]+(?:/[\w.-]+)+?)/-/merge_requests/(\d+)")
_KEY = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")
MAX_CONTEXT_DESCRIPTION = 8000
MAX_CONTEXT_DIFF = 12000
_DATA = re.compile(r"\bdata:\s*(.+)$", re.IGNORECASE | re.DOTALL)


@dataclass
class Refs:
    mrs: list = field(default_factory=list)  # (project, iid)
    keys: list = field(default_factory=list)
    test_data: str = ""


@dataclass
class Deps:
    gitlab: Any
    jira: Any
    make_plan: Callable | None
    catalog: Any
    testdata: Any


def parse(text: str) -> Refs:
    data = _DATA.search(text)
    refs = Refs(test_data=data.group(1).strip() if data else "")
    head = text[:data.start()] if data else text
    for project, iid in _MR.findall(head):
        if (project, int(iid)) not in refs.mrs:
            refs.mrs.append((project, int(iid)))
    for key in _KEY.findall(_MR.sub(" ", head)):
        if key not in refs.keys:
            refs.keys.append(key)
    return refs


def collect(refs: Refs, gl, jira, projects=()) -> tuple[dict, list[dict], list[dict]]:
    """(one ticket for the planner, the MRs, their changes). Keys come from the input or the MR titles.
    An empty projects allow-list means any Jira project."""
    refused = [k for k in refs.keys if projects and k.split("-")[0] not in projects]
    if refused:
        raise ValueError(f"Only {', '.join(projects)} tickets can be planned, not {', '.join(refused)}.")
    mrs = [gl.get_mr(project, iid) for project, iid in refs.mrs]
    keys = list(refs.keys)
    title_keys = []
    for mr in mrs:
        for key in _KEY.findall(mr.get("title") or ""):
            if key not in keys and key not in title_keys and (not projects or key.split("-")[0] in projects):
                title_keys.append(key)
    seen = {(m["project"], m["iid"]) for m in mrs}
    for key in refs.keys:
        for mr in gl.find_mrs(key):
            if mr.get("state") in ("opened", "merged") and (mr["project"], mr["iid"]) not in seen:
                seen.add((mr["project"], mr["iid"]))
                mrs.append(mr)
    tickets = [ticket_from_issue(jira.get_issue(k)) for k in keys]
    for key in title_keys:
        try:
            tickets.append(ticket_from_issue(jira.get_issue(key)))
        except Exception:  # not a Jira ticket, e.g. SHA-256 in an MR title
            continue
    ticket = _ticket(tickets, mrs)
    if refs.test_data:  # a comment, as Jira descriptions can be structured documents
        ticket["comments"] = [*ticket["comments"], {"author": "requester", "body": f"Test data from the requester: {refs.test_data}"}]
    return ticket, mrs, [change_for(m, gl) for m in mrs]


def _ticket(tickets: list[dict], mrs: list[dict]) -> dict:
    """Several tickets are planned as one change; with no ticket the MRs describe it."""
    if not tickets:
        return {"key": "+".join(f"!{m['iid']}" for m in mrs), "type": "", "labels": [], "comments": [],
                "summary": "; ".join(m.get("title", "") for m in mrs),
                "description": "\n\n".join(m.get("description") or "" for m in mrs)}
    if len(tickets) == 1:
        return tickets[0]
    return {"key": "+".join(t["key"] for t in tickets), "type": tickets[0]["type"],
            "labels": sorted({label for t in tickets for label in t["labels"]}),
            "comments": [c for t in tickets for c in t["comments"]],
            "summary": "; ".join(t["summary"] for t in tickets),
            "description": "\n\n".join(f"{t['key']}: {t['summary']}\n{t['description'] or ''}" for t in tickets)}


def _planner_env(env, out: Path) -> dict:
    """The planner's cost cap: the plan stage cap (QA_RUN_COST_CAP_USD overrides it), never above what the run has left."""
    try:
        budget = Budget.load(out / "cost.json", cap_from_env(env))
        stage_cap = float(env.get("QA_RUN_COST_CAP_USD") or STAGE_CAPS["plan"])
    except ValueError:  # a bad cap value is reported where the spend is recorded
        return dict(env)
    return {**env, "QA_RUN_COST_CAP_USD": str(max(0.0, min(stage_cap, budget.cap_usd - budget.spent)))}


def run(env, out: Path, deps: Deps) -> dict:
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    refs = parse(env.get("QH_VALIDATE") or "")
    if not (refs.mrs or refs.keys):
        result = {"error": "No MR link or ticket key found. Example: qualityhub validate MES-000 <MR link>"}
    else:
        try:
            projects = tuple(p.strip() for p in (env.get("QH_JIRA_PROJECTS") or "").split(",") if p.strip())
            ticket, mrs, changes = collect(refs, deps.gitlab, deps.jira, projects)
            plan = deps.make_plan(ticket, changes, deps.catalog, deps.testdata, env=_planner_env(env, out))
            plan_dict = plan.to_dict()
            for s in plan_dict.get("scenarios") or []:
                if s.get("catalog_id") and not s.get("limit"):  # a limited row is checked by hand, never by a test
                    s["test"] = deps.catalog.by_id(s["catalog_id"]).test
            tests = sorted({s["test"] for s in plan_dict.get("scenarios") or []
                            if s.get("test") and s.get("category") != "smoke"})
        except Exception as exc:  # noqa: BLE001 - shown in Slack instead of a bare "could not be planned"
            result = {"error": f"Planning failed: {str(exc)[:300]}"}
            (out / "plan.json").write_text(json.dumps(result, indent=2))
            return result
        result = {"ticket": ticket["key"], "summary": ticket["summary"], "test_data": refs.test_data,
                  "mrs": [{"project": m["project"], "iid": m["iid"], "title": m.get("title", ""),
                           "url": f"https://ci.example.com/{m['project']}/-/merge_requests/{m['iid']}"} for m in mrs],
                  "plan": plan_dict,
                  "tests": tests}
        try:  # the generator's inputs; a failure here must not lose a good plan
            _write_context(out, ticket, mrs, changes)
            _record_spend(out, env, plan)
        except Exception as exc:  # noqa: BLE001
            print(f"Generator inputs not written: {exc}", file=sys.stderr)
    (out / "plan.json").write_text(json.dumps(result, indent=2))
    return result


def _write_context(out: Path, ticket: dict, mrs: list[dict], changes: list[dict]) -> None:
    """What the test generator reads: the ticket and the diff of each repo, cut to a fixed size."""
    ctx = {"ticket": {"key": ticket["key"], "summary": ticket.get("summary", ""),
                      "description": str(ticket.get("description") or "")[:MAX_CONTEXT_DESCRIPTION]},
           "changes": [{"repo": c["repo"], "mr": m["iid"], "diff": str(c.get("diff") or "")[:MAX_CONTEXT_DIFF]}
                       for m, c in zip(mrs, changes)]}
    (out / "context.json").write_text(json.dumps(ctx, indent=2))


def _record_spend(out: Path, env, plan: Any) -> None:
    usd = float(getattr(plan, "cost_usd", 0) or 0)
    Budget.load(out / "cost.json", cap_from_env(env)).add("plan", model_for("plan", env), usd)


def default_deps(env) -> Deps:
    from ticket_ci import catalog, gitlab, jira, planner, testdata

    return Deps(gitlab=gitlab.from_env(env), jira=jira.from_env(env), make_plan=planner.make_plan,
                catalog=catalog.load(REPO_ROOT / "catalog" / "scenarios.yaml"),
                testdata=testdata.load(REPO_ROOT / "test-data" / "staging.yaml"))


if __name__ == "__main__":
    result = run(os.environ, Path(sys.argv[1] if len(sys.argv) > 1 else "qualityhub-plan"), default_deps(os.environ))
    print(result.get("error") or f"Planned {result['ticket']}: {len(result['plan'].get('scenarios') or [])} scenarios")
