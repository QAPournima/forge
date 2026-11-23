"""The validate page: the AI test plan, the catalog tests that ran for it, and what still needs a person."""

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from ondemand.report_builder import (ReportMeta, _boxes, _copy, _evidence, _status, _summary_row, _t, _tile)
from ondemand.report_page import LOGO, SCRIPT, STATUS, STYLE

COVERAGE_NOTE = ("All scenarios were identified by the QualityHub QA agent, so some edge cases may be missing; "
                 "100% coverage is not guaranteed. If you need more coverage or spot a missed case, contact the team.")
_REGRESSION = {"regression", "smoke"}
_UK = ZoneInfo("Europe/London")
_CHIPS = [("pass", "Passed"), ("fail", "Failed"), ("skip", "Skipped"), ("not-run", "Not run")]


def _file(path) -> str:
    return str(path or "").removeprefix("./")


def group_rows(plan: dict, results: list[dict] | None) -> dict:
    """Plan rows as (scenario, results recorded by its catalog test file); other results are "extra"."""
    results = [r for r in results if isinstance(r, dict)] if isinstance(results, list) else []
    groups = {"covered": [], "regression": [], "todo": [], "extra": []}
    linked = set()
    for s in (plan.get("plan") or {}).get("scenarios") or []:
        if not s.get("catalog_id"):
            groups["todo"].append(s)
            continue
        mine = [r for r in results if s.get("test") and _file(r.get("test_file")) == _file(s["test"])]
        linked.update(id(r) for r in mine)
        groups["regression" if s.get("category") in _REGRESSION else "covered"].append((s, mine))
    groups["extra"] = [r for r in results if id(r) not in linked]
    return groups


def _row_status(results: list[dict]) -> str:
    statuses = [_status(r) for r in results]
    if "fail" in statuses:
        return "fail"
    if not statuses:
        return "not-run"
    return "skip" if all(x == "skip" for x in statuses) else "pass"


def unit_statuses(results: list[dict]) -> list[str]:
    """One status per automated test: results from one test file are one test; a result with no file counts alone."""
    by_file: dict[str, list[dict]] = {}
    for i, r in enumerate(results):
        by_file.setdefault(_file(r.get("test_file")) or f"#{i}", []).append(r)
    return [_row_status(rs) for rs in by_file.values()]


def _ran_row(scenario: dict, results: list[dict], run_dir: Path | None, out_dir: Path) -> str:
    status = _row_status(results)
    meta = " · ".join(filter(None, [scenario.get("category"), scenario.get("catalog_id")]))
    body = _boxes(scenario.get("expected"), None, {})
    for result in results:
        actual = result.get("error") if _status(result) == "fail" else None
        body += f'<h4>Result: {_t(result.get("scenario_name") or "")} ({_status(result)})</h4>' + _boxes(None, actual, {})
        if run_dir:
            body += _evidence(_copy(run_dir, result.get("screenshot_path"), out_dir / "img"),
                              _copy(run_dir, result.get("video_path"), out_dir / "vid"), None)
    return (f'<details class="accordion-row" data-s="{status}"{" open" if status == "fail" else ""}>'
            f'{_summary_row(status, _t(scenario.get("title", "")), _t(meta))}<div class="row-body">{body}</div></details>')


def _todo_row(scenario: dict) -> str:
    steps = "".join(f"<li>{_t(s)}</li>" for s in scenario.get("steps") or [])
    body = (f"<ol>{steps}</ol>" if steps else "") + _boxes(scenario.get("expected"), None, {})
    return (f'<details class="accordion-row" data-s="not-run">'
            f'{_summary_row("not-run", _t(scenario.get("title", "")), _t(scenario.get("category", "")))}'
            f'<div class="row-body">{body}</div></details>')


PLAN_STYLE = """
.gap-card,.ac-card{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:11px 14px;margin-bottom:8px}
.gap-card .tag,.ac-card .tag{display:inline-block;font-size:11px;font-weight:600;padding:1px 7px;border-radius:999px;margin-right:8px;background:var(--muted-bg);color:var(--muted)}
.gap-card p{margin:4px 0 0;color:var(--muted);font-size:13px}
.ac-card{display:flex;align-items:baseline;gap:10px}.ac-id{font-weight:700;color:var(--accent)}.ac-text{flex:1}
.muted-line{color:var(--muted);font-size:13px;margin:4px 0 20px}
"""
_PATH = re.compile(r"[\w.-]+(?:/[\w.-]+)+\.\w+")


def _with_code(text: str) -> str:
    """Escaped text with anything that looks like a file path in <code>."""
    out, last = [], 0
    for m in _PATH.finditer(text):
        out += [_t(text[last:m.start()]), f"<code>{_t(m.group())}</code>"]
        last = m.end()
    return "".join(out) + _t(text[last:])


def _gap_card(tag: str, text: str) -> str:
    title, _, reason = str(text).partition(": ")
    return (f'<div class="gap-card"><span class="tag">{tag}</span><b>{_with_code(title)}</b>'
            f'{f"<p>{_with_code(reason)}</p>" if reason else ""}</div>')


def _gaps_section(body: dict) -> str:
    cards = ([_gap_card("Unit tests", t) for t in body.get("covered_elsewhere") or []]
             + [_gap_card("Left out", t) for t in body.get("left_out") or []])
    na = [f'{_t(n["category"])} ({_t(n["reason"])})' if n.get("category") and n.get("reason")
          else _t(n.get("category") or n.get("reason")) for n in body.get("not_applicable") or []
          if n.get("category") or n.get("reason")]
    if not cards and not na:
        return ""
    note = f'<p class="muted-line">Not applicable for this ticket: {" · ".join(na)}</p>' if na else ""
    return f'<h3 class="group-title">Not testable on staging / left out</h3>{"".join(cards)}{note}'


def _acs_section(acs: list[dict]) -> str:
    if not acs:
        return ""
    pill = '<span class="tag">Inferred</span>'
    cards = "".join(
        f'<div class="ac-card"><span class="ac-id">AC{i}</span><span class="ac-text">{_t(a.get("text"))}</span>'
        f'{pill if a.get("inferred") else ""}</div>' for i, a in enumerate(acs, 1))
    note = " (inferred by AI: the ticket has no written ACs)" if all(a.get("inferred") for a in acs) else ""
    return f'<h3 class="group-title">Acceptance criteria · {len(acs)}{note}</h3>{cards}'


def _moment(raw: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat((raw or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def _clock(moment: datetime) -> str:
    return moment.astimezone(_UK).strftime("%-I:%M %p").lower()


def _run_window(meta: ReportMeta, env) -> str:
    """From the CI job start (pytest's own duration leaves out set-up) to when results were recorded."""
    end = _moment(meta.generated_at)
    begin = _moment(env.get("CI_JOB_STARTED_AT"))
    if not begin and end and meta.duration_seconds is not None:
        begin = end - timedelta(seconds=meta.duration_seconds)
    if not end or not begin:
        return ""
    start, finish = _clock(begin), _clock(end)
    if start[-2:] == finish[-2:]:
        start = start[:-3]
    return f"{start}–{finish}"


def _repo(mr: dict) -> str:
    return str(mr.get("project") or "").rsplit("/", 1)[-1]


def _mr_title(mrs: list[dict]) -> str:
    by_repo: dict[str, list[str]] = {}
    for mr in mrs:
        by_repo.setdefault(_repo(mr), []).append(f"!{mr.get('iid')}")
    return " + ".join(" ".join(filter(None, [repo, " + ".join(iids)])) for repo, iids in by_repo.items())


def _facts(plan: dict, meta: ReportMeta, env, ran: bool) -> str:
    """The labelled grid under the title; a row with no data is left out."""
    rows = []
    if plan.get("ticket"):
        jira = (env.get("JIRA_BASE_URL") or "https://jira.example.com").rstrip("/")
        rows.append(("Ticket under test", f'<a href="{_t(jira)}/browse/{_t(plan["ticket"])}">{_t(plan["ticket"])}</a> '
                                          f'{_t(plan.get("summary") or "")}'))
    if plan.get("mrs"):
        rows.append(("MRs under test", " · ".join(f'<a href="{_t(m.get("url"))}">!{_t(m.get("iid"))}</a> ({_t(_repo(m))})'
                                                  for m in plan["mrs"])))
    sha = env.get("CI_COMMIT_SHORT_SHA")
    rows.append(("Environment", " · ".join(filter(None, ["staging", sha and f"canary {_t(env.get('CI_COMMIT_REF_NAME') or 'main')} <code>{_t(sha)}</code>",
                                                         "Playwright on Google Chrome"]))))
    if env.get("QH_REQUESTED_BY"):
        rows.append(("Requested by", _t(env["QH_REQUESTED_BY"])))
    if window := _run_window(meta, env):
        rows.append(("Run window (UK time)", window))
    links = []
    if env.get("QH_PLAN_JOB") and env.get("CI_PROJECT_URL"):
        links.append(f'<a href="{_t(env["CI_PROJECT_URL"])}/-/jobs/{_t(env["QH_PLAN_JOB"])}">Plan job</a>')
    if env.get("CI_PIPELINE_URL"):
        links.append(f'<a href="{_t(env["CI_PIPELINE_URL"])}">{"Run" if ran else "Plan"} pipeline</a>')
    if links:
        rows.append(("Pipeline", " · ".join(links)))
    return "".join(f"<div><dt>{label}</dt><dd>{value}</dd></div>" for label, value in rows)


FAILED = "Failed (product bug)"
_AI_TAGS = ("Catalog test", "AI-written test", "AI agent", "By hand (limit)")
_QA_FIELDS = (("intent", "Intent"), ("user_impact", "User impact"), ("assumptions", "Assumptions"))
_QA_LISTS = (("risks", "Risks"), ("could_go_wrong", "Could go wrong"), ("regression_areas", "Regression areas"))
AI_STYLE = """
.hypo{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:11px 14px;margin:0 0 12px}
.hypo h3{margin:0 0 4px;font-size:14px}.hypo p{margin:0}
.qa-thinking{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:8px 14px;margin:0 0 12px}
.qa-thinking summary{cursor:pointer;font-weight:600}
.tag{display:inline-block;font-size:11px;font-weight:600;padding:1px 7px;border-radius:999px;margin-right:6px;background:var(--muted-bg);color:var(--muted)}
summary .status-badge{white-space:normal;text-align:left;max-width:46%}
"""


def _css(status: str) -> str:
    if status.startswith("Passed"):
        return "pass"
    return "fail" if status == FAILED else "skip"


def final_rows(plan: dict, results: list[dict] | None, ai_final: dict, part: str = "") -> list[dict]:
    """One row per planned scenario: its final status, how it was checked and what backs it.
    In a split run (part "1" or "2") only the rows this run owns are listed."""
    results = [r for r in results if isinstance(r, dict)] if isinstance(results, list) else []
    by_id = {r.get("id"): r for r in ai_final.get("rows") or [] if isinstance(r, dict)}
    rows = []
    for s in (plan.get("plan") or {}).get("scenarios") or []:
        if not isinstance(s, dict):
            continue
        by_hand = s.get("limit") or s.get("category") == "signal"
        if part == "2" and (s.get("test") or by_hand):
            continue  # part 1 reports the catalog tests and the rows checked by hand
        if part and not (s.get("test") or by_hand) and s.get("id") not in by_id:
            continue  # an AI row the other run owns
        if s.get("test") and not s.get("limit"):
            mine = [r for r in results if _file(r.get("test_file")) == _file(s["test"])]
            state = _row_status(mine) if mine else "not-run"
            status = {"pass": "Passed", "fail": FAILED, "skip": "Skipped: catalog test skipped"}.get(state, "Skipped: catalog test did not run")
            rows.append({"scenario": s, "status": status, "how": "Catalog test", "results": mine, "ai": None})
            continue
        entry = by_id.get(s.get("id")) or {}
        rows.append({"scenario": s, "status": entry.get("status") or "Skipped: not run",
                     "how": entry.get("how") if entry.get("how") in _AI_TAGS else "AI-written test",
                     "results": [], "ai": entry or None})
    return rows


def _ai_evidence(entry: dict | None, ai_dir, out_dir: Path) -> str:
    if not entry:
        return ""
    parts = []
    errors = [a.get("error") for a in entry.get("attempts") or [] if isinstance(a, dict) and a.get("error")]
    if errors and _css(entry.get("status") or "") != "pass":
        parts.append(f"<div><h4>Actual</h4><p>{_t(errors[-1])}</p></div>")
    if entry.get("reason"):
        parts.append(f"<div><h4>Reason</h4><p>{_t(entry['reason'])}</p></div>")
    texts = [e.get("value") for e in entry.get("evidence") or [] if isinstance(e, dict) and e.get("type") == "text"]
    if texts:
        parts.append("<div><h4>Evidence</h4>" + "".join(f"<p>{_t(x)}</p>" for x in texts) + "</div>")
    shots = []
    for e in entry.get("evidence") or []:
        if isinstance(e, dict) and e.get("type") == "screenshot" and ai_dir:
            name = Path(str(e.get("value") or "")).name
            if name and (rel := _copy(Path(ai_dir), name, out_dir / "img")):
                shots.append(f'<figure class="artifact-card"><a href="{_t(rel)}"><img src="{_t(rel)}" alt="Screenshot" '
                             f'loading="lazy"></a><figcaption>Screenshot</figcaption></figure>')
    return "".join(parts) + (f'<div class="artifacts">{"".join(shots)}</div>' if shots else "")


def _ai_row(row: dict, run_dir, ai_dir, out_dir: Path) -> str:
    s, status = row["scenario"], row["status"]
    css = _css(status)
    steps = "".join(f"<li>{_t(x)}</li>" for x in s.get("steps") or [])
    body = (f"<ol>{steps}</ol>" if steps else "") + _boxes(s.get("expected"), None, {})
    for result in row["results"]:
        actual = result.get("error") if _status(result) == "fail" else None
        body += f'<h4>Result: {_t(result.get("scenario_name") or "")} ({_status(result)})</h4>' + _boxes(None, actual, {})
        if run_dir:
            body += _evidence(_copy(run_dir, result.get("screenshot_path"), out_dir / "img"),
                              _copy(run_dir, result.get("video_path"), out_dir / "vid"), None)
    body += _ai_evidence(row["ai"], ai_dir, out_dir)
    tags = (f'<span class="tag">{_t(s.get("priority") or "P3")}</span><span class="tag">{_t(row["how"])}</span>')
    label, icon, klass = STATUS[css]
    meta = " · ".join(filter(None, [s.get("id"), s.get("category")]))
    summary = (f'<summary><span class="row-status-icon {klass}">{icon}</span>'
               f'<span class="row-name">{tags}{_t(s.get("title", ""))}<span class="row-meta">{_t(meta)}</span></span>'
               f'<span class="row-duration"></span><span class="status-badge {klass}">{_t(status)}</span></summary>')
    return (f'<details class="accordion-row" data-s="{css}"{" open" if css == "fail" else ""}>'
            f'{summary}<div class="row-body">{body}</div></details>')


def _setup_cards(plan_body: dict, ai_final: dict) -> str:
    setup = plan_body.get("setup") or []
    if not setup:
        return ""
    by_id = {r.get("id"): r for r in ai_final.get("rows") or [] if isinstance(r, dict)}
    cards = ""
    for x in setup:
        entry = by_id.get(x.get("id")) or {}
        status = entry.get("status") or "Skipped: not run"
        how = f"<p>{_t(x['how'])}</p>" if x.get("how") else ""
        cards += (f'<div class="gap-card"><span class="tag">{_t(status)}</span><b>{_t(x.get("check") or x.get("id"))}</b>{how}</div>')
    return f'<h3 class="group-title">Setup</h3>{cards}'


def _qa_thinking(qa: dict) -> str:
    if not isinstance(qa, dict) or not qa:
        return ""
    parts = [f"<p><b>{label}:</b> {_t(qa[key])}</p>" for key, label in _QA_FIELDS if qa.get(key)]
    for key, label in _QA_LISTS:
        if qa.get(key):
            items = qa[key] if isinstance(qa[key], list) else [qa[key]]
            parts.append(f"<p><b>{label}</b></p><ul>{''.join(f'<li>{_t(x)}</li>' for x in items)}</ul>")
    return f'<details class="qa-thinking"><summary>QA thinking</summary>{"".join(parts)}</details>' if parts else ""


def _cap(env) -> float:
    try:
        return float(env.get("QA_VALIDATE_CAP_USD") or 9.0)
    except ValueError:
        return 9.0



def _badge(statuses: list[str], by_hand: int) -> tuple[str, str]:
    """(css class, text) for the status badge in the top bar."""
    hand = f" · {by_hand} to check by hand" if by_hand else ""
    failed, passed = statuses.count("fail"), statuses.count("pass")
    if failed:
        return "s-fail", f"✕ {failed} failed{hand}"
    if not statuses:
        return "s-notrun", f"– Nothing automated ran{hand}"
    if passed == len(statuses):
        return "s-pass", f"✓ All {passed} automated checks passed{hand}"
    return "s-skip", f"– {passed} passed · {len(statuses) - passed} skipped{hand}"


def build_plan_report(plan: dict | None, run_dir: Path | None, out_dir: Path, meta: ReportMeta,
                      plan_missing: bool = False, env=None, ai_final: dict | None = None, ai_dir=None) -> Path:
    results = None
    if run_dir:
        try:
            results = json.loads((Path(run_dir) / "results.json").read_text())
        except (FileNotFoundError, ValueError):
            results = None
        if not isinstance(results, list):
            results = None
    plan = plan or {}
    body = plan.get("plan") or {}
    g = group_rows(plan, results)
    env = os.environ if env is None else env
    out_dir.mkdir(parents=True, exist_ok=True)

    ran = list({id(r): r for _, rs in g["covered"] + g["regression"] for r in rs}.values()) + g["extra"]
    statuses = unit_statuses(ran)
    gaps = list(body.get("covered_elsewhere") or []) + list(body.get("left_out") or [])
    identified = len(g["covered"]) + len(g["regression"]) + len(g["todo"])
    tiles = "".join([_tile("identified", identified, "Identified"), _tile("ran", len(statuses), "Ran"),
                     _tile("passed", statuses.count("pass"), "Passed", "good"),
                     _tile("failed", statuses.count("fail"), "Failed", "danger"),
                     _tile("not-automated", len(g["todo"]), "Not automated yet", "info"),
                     _tile("not-testable", len(gaps), "Not testable / left out", "skipped")])

    covered = "".join(_ran_row(s, r, run_dir, out_dir) for s, r in g["covered"])
    regression = "".join(_ran_row(s, r, run_dir, out_dir) for s, r in g["regression"])
    regression += "".join(_ran_row({"title": r.get("scenario_name"), "category": "also run by the same test"},
                                   [r], run_dir, out_dir) for r in g["extra"])
    todo = "".join(_todo_row(s) for s in g["todo"])
    missing = '<p class="notice">The test plan could not be loaded; only the run results are shown.</p>' if plan_missing else ""
    triage = body.get("triage") or {}
    ticket, summary = plan.get("ticket"), (plan.get("summary") or "").strip().rstrip(".")
    heading = _t(f"{ticket} validation" + (f": {_mr_title(plan['mrs'])}" if plan.get("mrs") else "")
                 if ticket else meta.subtitle or meta.public_id)
    subtitle = _t(f"{summary}. " if summary else "") + "Staging only, test accounts only."
    when = _moment(meta.generated_at) or datetime.now(timezone.utc)
    run_number = " · ".join(_t(x) for x in dict.fromkeys(filter(None, [ticket, meta.public_id])))
    badge_css, badge = _badge(statuses, len(g["todo"]))
    verdict_css = {"s-fail": " v-fail", "s-pass": " v-pass"}.get(badge_css, "")
    verdict = [f"<b>Needs a manual check:</b> {len(g['todo'])} scenarios, listed under Identified · not automated yet."
               if g["todo"] else "",
               f"<b>Not testable on staging:</b> {len(gaps)}, listed below." if gaps else "",
               f"<b>AI triage:</b> {_t(triage['reason'])}" if triage.get("reason") else ""]
    verdict_items = "".join(f"<li>{v}</li>" for v in verdict if v)
    lead = (f"{statuses.count('pass')} of {len(statuses)} automated checks passed"
            + (f", {statuses.count('fail')} failed." if statuses.count("fail") else ".")) if statuses \
        else "No automated check ran for this change."
    row_states = ([_row_status(rs) for _, rs in g["covered"] + g["regression"]]
                  + [_row_status([r]) for r in g["extra"]] + ["not-run"] * len(g["todo"]))
    chips = [("all", f"All {len(row_states)}")] + [(k, f"{label} {row_states.count(k)}")
                                                    for k, label in _CHIPS if row_states.count(k)]
    ai_top = ai_cost = ai_summary = scenario_rows = extra_rows = ""
    if isinstance(ai_final, dict) and isinstance(ai_final.get("rows"), list):
        finals = final_rows(plan, results, ai_final, str(env.get("QH_AI_PART") or ""))
        states = [_css(r["status"]) for r in finals]
        n_pass, n_fail, n_skip = states.count("pass"), states.count("fail"), states.count("skip")
        (out_dir / "counts.json").write_text(json.dumps(
            {"total": len(finals), "passed": n_pass, "failed": n_fail, "skipped": n_skip}))
        tiles = "".join([_tile("identified", len(finals), "Scenarios"), _tile("passed", n_pass, "Passed", "good"),
                         _tile("failed", n_fail, "Failed", "danger"), _tile("skipped", n_skip, "Skipped", "skipped")])
        lead = f"{n_pass} of {len(finals)} scenarios passed" + (f", {n_fail} failed" if n_fail else "") \
            + (f", {n_skip} skipped." if n_skip else ".")
        if n_fail:
            badge_css, badge = "s-fail", f"✕ {n_fail} failed"
        elif n_pass == len(finals):
            badge_css, badge = "s-pass", f"✓ All {n_pass} scenarios passed"
        else:
            badge_css, badge = "s-skip", f"– {n_pass} passed · {n_skip} skipped"
        verdict_css = {"s-fail": " v-fail", "s-pass": " v-pass"}.get(badge_css, "")
        verdict_items = ""
        summary = ai_final.get("summary")
        if isinstance(summary, dict) and summary.get("summary"):
            ai_summary = f'<p class="ai-summary">{_t(summary["summary"])}</p>'
        try:
            spent = float(ai_final.get("cost_usd") or 0)
        except (TypeError, ValueError):
            spent = 0.0
        ai_cost = f'<p class="muted-line">AI cost: ${spent:.2f} of ${_cap(env):.2f}</p>'
        scenario_rows = "".join(_ai_row(r, run_dir, ai_dir, out_dir) for r in finals)
        covered = regression = todo = ""
        extra_rows = "".join(_ran_row({"title": r.get("scenario_name"), "category": "also run by the same test"},
                                      [r], run_dir, out_dir) for r in g["extra"])
        row_states = states
        chips = [("all", f"All {len(row_states)}")] + [(k, f"{label} {row_states.count(k)}")
                                                        for k, label in _CHIPS if row_states.count(k)]
        hypothesis = body.get("hypothesis")
        ai_top = (f'<section class="hypo"><h3>Hypothesis</h3><p>{_t(hypothesis)}</p></section>' if hypothesis else "") \
            + _qa_thinking(body.get("qa_thinking")) + _setup_cards(body, ai_final)
    chip_html = "".join(f'<button class="filter-chip" aria-pressed="{"true" if k == "all" else "false"}" '
                        f'data-f="{k}">{label}</button>' for k, label in chips)

    def group(title: str, rows: str) -> str:
        return f'<h3 class="group-title">{title}</h3>{rows}' if rows else ""

    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>QualityHub {_t(meta.public_id)}</title>
<style>{STYLE}{PLAN_STYLE}{AI_STYLE if ai_top or ai_cost else ""}</style>
</head>
<body>
<div class="wrap">
<header class="report-topbar">
  <div class="report-brand">{LOGO}QualityHub test report <span class="run-number">· {run_number} · {when.astimezone(_UK).strftime("%-d %b %Y")}</span></div>
  <span class="status-badge {badge_css}">{badge}</span>
</header>
<h1>{heading}</h1>
<p class="subtitle">{subtitle}</p>
<dl class="report-meta">{_facts(plan, meta, env, run_dir is not None)}</dl>
{missing}
<section class="summary-tiles" aria-label="Summary">{tiles}</section>
<section class="verdict{verdict_css}"><h2>Verdict</h2><p>{lead}</p>{ai_summary}{f"<ul>{verdict_items}</ul>" if verdict_items else ""}</section>
{ai_top}
<div class="filters" role="group" aria-label="Filter by status">{chip_html}</div>
{group("Scenarios", scenario_rows + extra_rows) if ai_cost else ""}
{group("Covered by an automated test (ran)", covered)}
{group("Regression: existing behaviour", regression)}
{group("Identified · not automated yet", todo)}
{_gaps_section(body)}
{_acs_section(body.get("acs") or [])}
{ai_cost}
<p class="footer">{_t(COVERAGE_NOTE)}<br>Phone numbers and Twilio SIDs show the last 4 characters only.</p>
</div>
<script>{SCRIPT}</script>
</body>
</html>
"""
    index = out_dir / "index.html"
    index.write_text(page)
    return index


def main(argv: list[str]) -> int:
    try:
        plan = json.loads(Path(argv[0]).read_text())
    except (FileNotFoundError, ValueError):
        print("No plan.json, no plan page built.")
        return 0
    if not isinstance(plan, dict):
        print("plan.json is not a plan, no plan page built.")
        return 0
    if plan.get("error"):
        print("The plan has an error, no plan page built.")
        return 0
    meta = ReportMeta(public_id=plan.get("ticket") or "QualityHub plan", subtitle="Test plan")
    print(f"Plan page: {build_plan_report(plan, None, Path(argv[1]), meta)}")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))
