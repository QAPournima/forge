"""Per-area progress of a local canary run, read from its pytest -v log, and the live status page."""

import html
import re
from pathlib import PurePosixPath

# Run and report order. The first keyword found in a file name decides its area.
AREAS = ["Login", "Public shop", "Inbox and UI", "Group messages", "SMS", "MMS", "WhatsApp", "Templates"]
_KEYWORDS = [("login", "Login"), ("template", "Templates"), ("group", "Group messages"),
             ("whatsapp", "WhatsApp"), ("mms", "MMS"), ("sms", "SMS")]
_WORDS = {"sms": "SMS", "mms": "MMS", "ui": "UI", "whatsapp": "WhatsApp", "ivr": "IVR", "crud": "CRUD"}

_RESULT = re.compile(r"^(tests/[^:\s]+)::(\S+) (PASSED|FAILED|SKIPPED|ERROR|XFAIL|XPASS)")
_STARTED = re.compile(r"^(tests/[^:\s]+)::(\S+)")
_REASON = re.compile(r"^(?:FAILED|ERROR) (tests/[^:\s]+)::\S+ - (.+)$")
# pytest's one-line summary drops the message when the line is too long, so read each failure section too.
_SECTION = re.compile(r"^_{3,} (?:ERROR at (?:setup|teardown) of )?(test_\S+) _{3,}$")
_ERROR_LINE = re.compile(r"^E\s+(.+)$")
_SCREENSHOT = re.compile(r"\s*\(screenshot: .*$")
_OUTCOME = {"PASSED": "passed", "XPASS": "passed", "FAILED": "failed", "ERROR": "failed",
            "SKIPPED": "skipped", "XFAIL": "skipped"}


_SUMMARY = re.compile(r"^=+ (.+) in ([\d.]+)s")
_COUNT = re.compile(r"(\d+) (passed|failed|skipped|error|errors|xfailed|xpassed)")


def pytest_summary(log: str) -> dict | None:
    """Counts and duration from pytest's last line, e.g. '8 failed, 22 passed, 4 skipped in 1514.53s'."""
    for line in reversed(log.splitlines()):
        found = _SUMMARY.match(line)
        if not found:
            continue
        counts = {"passed": 0, "failed": 0, "skipped": 0}
        for number, kind in _COUNT.findall(found.group(1)):
            key = {"error": "failed", "errors": "failed", "xfailed": "skipped", "xpassed": "passed"}.get(kind, kind)
            counts[key] += int(number)
        return {**counts, "total": sum(counts.values()), "duration_seconds": round(float(found.group(2)))}
    return None


_PREFIX = re.compile(r"^\S+Z [0-9a-f]{2}[OE]\+? ?")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def clean_trace(trace: str) -> str:
    """A GitLab job log as plain pytest output: no timestamp/stream prefixes, no colour codes."""
    lines = (_ANSI.sub("", _PREFIX.sub("", line)) for line in trace.replace("\r", "\n").splitlines())
    return "\n".join(lines)


def area_of(path: str) -> str:
    name = PurePosixPath(path).name
    if "amazon" in name or name.startswith("test_shop"):
        return "Public shop"
    return next((area for word, area in _KEYWORDS if word in name), "Inbox and UI")


def in_area_order(paths: list[str]) -> list[str]:
    return sorted(paths, key=lambda path: (AREAS.index(area_of(path)), path))


def readable(name: str) -> str:
    """test_send_sms_live.py or test_send_sms_from_tab -> 'Send SMS from tab'."""
    words = PurePosixPath(name).stem.removeprefix("test_").removesuffix("_live").split("_")
    text = " ".join(_WORDS.get(word, word) for word in words)
    return text[:1].upper() + text[1:]


def area_progress(files: list[str], log: str, finished: bool) -> list[dict]:
    """One row per area that has files, each with its tests in run order."""
    known = set(files)
    tests = {path: {"name": readable(path), "status": "waiting", "reason": None, "nodeid": path, "file": path}
             for path in files}
    order = list(files)
    current = None
    by_function = {}
    section = None
    for line in log.splitlines():
        heading = _SECTION.match(line)
        if heading:
            section = heading.group(1)
            continue
        error = _ERROR_LINE.match(line)
        if error and section in by_function and not by_function[section]["reason"]:
            by_function[section]["reason"] = _SCREENSHOT.sub("", error.group(1)).strip()
            continue
        reason = _REASON.match(line)
        if reason:
            path = reason.group(1)
            target = tests.get(path) or next(
                (tests[key] for key in tests if key.startswith(f"{path}::")), None)
            if target is not None and not target["reason"]:
                target["reason"] = reason.group(2)
            continue
        started = _STARTED.match(line)
        if not started or started.group(1) not in known:
            continue
        path, func = started.group(1), started.group(2)
        node = f"{path}::{func}"
        if node not in tests:
            if path in tests:
                test = tests.pop(path)
                order[order.index(path)] = node
            else:
                test = {"name": readable(func), "status": "waiting", "reason": None, "file": path}
                order.append(node)
            test["nodeid"] = node
            tests[node] = test
        test = tests[node]
        test["name"] = readable(func)
        test["file"] = path
        by_function[func] = test
        result = _RESULT.match(line)
        if result:
            test["status"] = _OUTCOME[result.group(3)]
            current = None
        else:
            test["status"] = "running"
            current = test
    if finished and current:
        current["status"] = "stopped"
    rows = []
    for area in AREAS:
        area_tests = [tests[key] for key in order if area_of(tests[key]["file"]) == area]
        if not area_tests:
            continue
        states = [t["status"] for t in area_tests]
        if "running" in states:
            status = "running"
        elif all(s == "waiting" for s in states):
            status = "waiting"
        elif "waiting" in states and not finished:
            status = "running"
        else:
            status = "done"
        rows.append({
            "area": area,
            "status": status,
            "total": len(area_tests),
            "passed": states.count("passed"),
            "failed": states.count("failed"),
            "skipped": states.count("skipped"),
            "tests": area_tests,
        })
    return rows


def current_step(log: str) -> str:
    """The test pytest has started and has not finished, or the last finished test."""
    current = ""
    last = ""
    for line in (log or "").splitlines():
        started = _STARTED.match(line)
        if not started:
            continue
        name = readable(started.group(2))
        if _RESULT.match(line):
            last = name
            current = ""
        else:
            current = name
    return current or last


def run_counts(rows: list[dict], log: str = "") -> dict:
    """Totals across areas for the Slack card; last is the most recently finished test in the log."""
    tests = [t for row in rows for t in row["tests"]]
    states = [t["status"] for t in tests]
    result = next((m for m in map(_RESULT.match, reversed(log.splitlines())) if m), None)
    last = {"name": readable(result.group(2)), "status": _OUTCOME[result.group(3)]} if result else None
    return {
        "total": len(tests),
        "done": sum(s in ("passed", "failed", "skipped") for s in states),
        "passed": states.count("passed"),
        "failed": states.count("failed"),
        "skipped": states.count("skipped"),
        "last": last,
    }


_ICON = {"passed": "✓", "failed": "✕", "skipped": "–", "running": "", "waiting": "", "stopped": "■"}
_LABEL = {"passed": "Passed", "failed": "Failed", "skipped": "Skipped", "running": "Running",
          "waiting": "Waiting", "stopped": "Stopped", "cancelled": "Cancelled", "queued": "Queued"}


def plan_info(request, finished: bool = False) -> dict | None:
    """What a validate run's live page adds: the plan's scenario counts and the titles that will not run."""
    if not getattr(request, "plan_job_id", None):
        return None
    ai_rows = list(getattr(request, "ai_rows", None) or [])
    return {"scenarios": request.plan_scenarios or len(request.tests) + len(ai_rows) + len(request.not_run),
            "automated": len(request.tests), "not_run": list(request.not_run), "ai_rows": ai_rows,
            "finished": finished}


def _plan_section(plan: dict) -> tuple[str, str]:
    """(line under the title, section at the bottom) for a validate run."""
    not_run = plan.get("not_run") or []
    ai_rows = plan.get("ai_rows") or []
    verb = "ran" if plan.get("finished") else "running"
    ai_count = f" · {len(ai_rows)} AI-written" if ai_rows else ""
    line = (f'<p class="meta">{plan["scenarios"]} scenarios planned · {plan["automated"]} automated {verb}'
            f'{ai_count} · {len(not_run)} not run</p>')
    ai_box = ""
    if ai_rows:
        items = "".join(
            f'<li class="test waiting"><span class="dot"></span><div class="name"><span class="tag">AI-written</span> '
            f'{html.escape(str(r.get("id") or ""))} · {html.escape(str(r.get("priority") or ""))} · '
            f'{html.escape(str(r.get("title") or ""))}</div></li>' for r in ai_rows)
        ai_box = (f'<section class="area waiting"><header><span class="dot"></span><h2>AI-written tests ({len(ai_rows)})</h2>'
                  f'<span class="count">Results on the final report</span></header><ul>{items}</ul></section>')
    if not not_run:
        return line, ai_box
    items = "".join(f'<li class="test waiting"><span class="dot"></span><div class="name">{html.escape(t)}</div></li>'
                    for t in not_run)
    return line, ai_box + (f'<section class="area waiting"><header><span class="dot"></span><h2>Not run ({len(not_run)})</h2>'
                           f'<span class="count">Listed on the final report with steps</span></header><ul>{items}</ul></section>')


def render_status_page(title: str, overall: str, rows: list[dict], elapsed: str, links: list[tuple[str, str]],
                       refresh: bool, plan: dict | None = None) -> str:
    total = sum(r["total"] for r in rows) or 1
    counts = {k: sum(r[k] for r in rows) for k in ("passed", "failed", "skipped")}
    done = sum(counts.values())
    bar = "".join(f'<span class="seg {k}" style="width:{100 * counts[k] / total:.2f}%"></span>' for k in counts)
    tiles = "".join(f'<div class="tile {k}"><b>{counts[k]}</b><span>{_LABEL[k]}</span></div>' for k in counts)
    tiles += f'<div class="tile"><b>{total - done}</b><span>To go</span></div>'
    sections = []
    for row in rows:
        items = []
        for test in row["tests"]:
            reason = f'<div class="reason">{html.escape(test["reason"])}</div>' if test["reason"] else ""
            evidence = ""
            if test.get("links"):
                evidence = '<div class="evidence">' + " · ".join(
                    f'<a href="{html.escape(url)}">{html.escape(label)}</a>' for label, url in test["links"]) + "</div>"
            items.append(f'<li class="test {test["status"]}"><span class="dot">{_ICON[test["status"]]}</span>'
                         f'<div class="name">{html.escape(test["name"])}{reason}{evidence}</div>'
                         f'<span class="state">{_LABEL[test["status"]]}</span></li>')
        ran = row["passed"] + row["failed"] + row["skipped"]
        area_state = "failed" if row["failed"] and row["status"] == "done" else row["status"]
        label = {"done": "Done", "running": "In progress", "waiting": "Waiting", "failed": "Done with failures"}
        sections.append(f'<section class="area {area_state}"><header><span class="dot"></span>'
                        f'<h2>{html.escape(row["area"])}</h2><span class="count">{ran}/{row["total"]}</span>'
                        f'<span class="badge">{label[area_state]}</span></header><ul>{"".join(items)}</ul></section>')
    unit, plan_line, not_run = "scenarios", "", ""
    if plan:
        unit = "automated tests"
        plan_line, not_run = _plan_section(plan)
    link_html = " · ".join(f'<a href="{html.escape(url)}">{html.escape(text)}</a>' for text, url in links)
    script = ("<script>setTimeout(async function tick(){try{const r=await fetch(location.href,{cache:'no-store'});if(r.redirected){location.href=r.url;return}"
              "const d=new DOMParser().parseFromString(await r.text(),'text/html');"
              "document.querySelector('main').replaceWith(d.querySelector('main'));"
              "if(d.querySelector('main').dataset.live==='1')setTimeout(tick,4000)}catch(e){setTimeout(tick,8000)}},4000)"
              "</script>") if refresh else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>
<style>{_CSS}</style></head><body><main data-live="{1 if refresh else 0}">
<div class="top"><div><h1>{html.escape(title)}</h1><p class="meta">{html.escape(elapsed)}</p></div>
<span class="pill {overall}">{_LABEL.get(overall, overall.title())}</span></div>{plan_line}
<div class="bar">{bar}</div><p class="meta">{done} of {total} {unit} finished</p>
<div class="tiles">{tiles}</div>{"".join(sections)}{not_run}<p class="links">{link_html}</p></main>{script}</body></html>"""


def render_notice(title: str, message: str, links: list[tuple[str, str]]) -> str:
    """Small page for the Run Tests link when the same request already exists."""
    buttons = "".join(f'<a class="btn" href="{html.escape(url)}">{html.escape(text)}</a>' for text, url in links)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>
<style>{_CSS}.btn{{display:inline-block;margin:12px 8px 0 0;padding:8px 14px;border-radius:8px;
border:1px solid var(--line);background:var(--card);text-decoration:none}}</style></head>
<body><main><h1>{html.escape(title)}</h1><p>{html.escape(message)}</p><p>{buttons}</p></main></body></html>"""


def render_confirm(title: str, message: str, button: str, action: str, fields: dict) -> str:
    """A link only shows this; the button posts, so a link preview or prefetch changes nothing."""
    hidden = "".join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">' for k, v in fields.items())
    return render_notice(title, message, []).replace(
        "<p></p></main>",
        f'<form method="post" action="{html.escape(action)}">{hidden}'
        f'<button class="btn" type="submit">{html.escape(button)}</button></form></main>')


_CSS = """
:root{--bg:#f6f7f9;--card:#fff;--text:#1d2330;--muted:#6b7385;--line:#e4e7ec;
--pass:#1f9d55;--fail:#d64545;--skip:#9aa3b2;--run:#2f6fdf;--wait:#c9ced8}
@media (prefers-color-scheme:dark){:root{--bg:#14171c;--card:#1d2128;--text:#e7eaf0;--muted:#98a1b2;
--line:#2c323c;--pass:#3fbf75;--fail:#ef6b6b;--skip:#6f7889;--run:#5b8ff0;--wait:#454c58}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
main{max-width:860px;margin:0 auto;padding:24px 16px 48px}
.top{display:flex;justify-content:space-between;align-items:flex-start;gap:12px}
h1{font-size:20px;margin:0 0 4px}.meta{color:var(--muted);margin:4px 0 0;font-size:13px}
.pill{padding:4px 12px;border-radius:999px;font-weight:600;font-size:13px;white-space:nowrap;
background:var(--line)}.pill.running{background:var(--run);color:#fff}.pill.passed{background:var(--pass);color:#fff}
.pill.failed{background:var(--fail);color:#fff}
.bar{display:flex;height:10px;border-radius:6px;overflow:hidden;background:var(--line);margin-top:18px}
.seg.passed{background:var(--pass)}.seg.failed{background:var(--fail)}.seg.skipped{background:var(--skip)}
.tiles{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:16px 0 20px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px}
.tile b{display:block;font-size:22px}.tile span{color:var(--muted);font-size:12px}
.tile.passed b{color:var(--pass)}.tile.failed b{color:var(--fail)}.tile.skipped b{color:var(--skip)}
.area{background:var(--card);border:1px solid var(--line);border-radius:12px;margin-bottom:12px;overflow:hidden}
.area header{display:flex;align-items:center;gap:10px;padding:12px 14px;border-bottom:1px solid var(--line)}
.area h2{font-size:15px;margin:0;flex:1}.count{color:var(--muted);font-size:13px}
.badge{font-size:12px;padding:2px 8px;border-radius:999px;background:var(--line)}
.area.running .badge{background:var(--run);color:#fff}.area.done .badge{background:var(--pass);color:#fff}
.area.failed .badge{background:var(--fail);color:#fff}
.area>header .dot{width:10px;height:10px;border-radius:50%;background:var(--wait)}
.area.running>header .dot{background:var(--run);animation:pulse 1.2s infinite}
.area.done>header .dot{background:var(--pass)}.area.failed>header .dot{background:var(--fail)}
.area.waiting{opacity:.75}
ul{list-style:none;margin:0;padding:4px 0}
.test{display:flex;align-items:flex-start;gap:10px;padding:7px 14px}
.test .dot{flex:none;width:20px;height:20px;border-radius:50%;display:grid;place-items:center;
font-size:12px;color:#fff;background:var(--wait);margin-top:1px}
.test.passed .dot{background:var(--pass)}.test.failed .dot{background:var(--fail)}
.test.skipped .dot,.test.stopped .dot{background:var(--skip)}
.test.running .dot{background:none;border:2px solid var(--run);border-top-color:transparent;animation:spin .9s linear infinite}
.test.running{background:color-mix(in srgb,var(--run) 10%,transparent)}
.tag{display:inline-block;font-size:11px;font-weight:600;padding:1px 7px;border-radius:999px;background:var(--line);color:var(--muted)}
.name{flex:1}.reason{color:var(--fail);font-size:12px;margin-top:2px;word-break:break-word}
.evidence{font-size:12px;margin-top:2px}.evidence a{margin-right:8px}
.state{color:var(--muted);font-size:12px}.test.running .state{color:var(--run);font-weight:600}
.links{margin-top:20px;font-size:13px}a{color:var(--run)}
@keyframes spin{to{transform:rotate(360deg)}}@keyframes pulse{50%{opacity:.35}}
@media (max-width:560px){.tiles{grid-template-columns:repeat(2,1fr)}}
"""
