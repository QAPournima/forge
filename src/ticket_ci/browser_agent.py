"""Browser agent: takes over an AI-written scenario that broke before its check, in the same Chrome over CDP.

Runs as its own process (it holds the LLM key; the test process never does):
    python -m ticket_ci.browser_agent --watch <dir> --cdp <port> --plan <plan.json> --out <out_dir> [--allow-host host]...
It answers each <id>.request.json (written by ai_run.request_takeover) with <id>.verdict.json and exits when <dir>/STOP exists.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

from ticket_ci import models
from ticket_ci.budget import STAGE_CAPS, Budget, cap_from_env, part_from_env

PROMPT = (Path(__file__).parent / "prompts" / "agent.md").read_text(encoding="utf-8")
DEFAULT_ALLOW_HOSTS = ("app.example.com", "console.example.com", "auth.example.com")
SNAPSHOT_MAX = 6000
MIN_EVIDENCE_CHARS = 12
BLOCKED_REASON_MAX = 200
CALL_TIMEOUT_S = 60
ACTION_TIMEOUT_MS = 5000
OLD_SNAPSHOT = "[older snapshot removed]"
LOGOUT_NAME = re.compile(r"log\s*out|sign\s*out", re.I)
LOGOUT = re.compile(r"log-?out|sign-?out", re.I)
SENTINEL = re.compile(r"(BEGIN|END)_UNTRUSTED\w*")
READ_MAX = 2000
MAX_OUT_TOKENS = 1500
INTERACTIVE = frozenset({"button", "link", "textbox", "searchbox", "checkbox", "radio", "combobox", "menuitem",
                         "menuitemcheckbox", "menuitemradio", "tab", "switch", "option", "slider", "spinbutton"})
STATUS_MAP = {"passed": "Passed", "failed": "Failed (product bug)"}
UNCLEAR = "Unclear, needs a look"

TOOLS = [
    {"name": "snapshot", "description": "Accessibility tree of the page; interactive lines carry an [eN] ref.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "click", "description": "Click the element with this ref.",
     "input_schema": {"type": "object", "properties": {"ref": {"type": "string"}}, "required": ["ref"]}},
    {"name": "fill", "description": "Type text into the element with this ref.",
     "input_schema": {"type": "object", "properties": {"ref": {"type": "string"}, "text": {"type": "string"}}, "required": ["ref", "text"]}},
    {"name": "press", "description": "Press a key, e.g. Enter.",
     "input_schema": {"type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"]}},
    {"name": "goto", "description": "Open a relative path or a URL on an allowed host.",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "screenshot", "description": "Save a screenshot; returns its path.",
     "input_schema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "read_text", "description": "Visible text of the element with this ref.",
     "input_schema": {"type": "object", "properties": {"ref": {"type": "string"}}, "required": ["ref"]}},
    {"name": "verdict", "description": "Final answer. passed/failed need evidence.",
     "input_schema": {"type": "object", "properties": {
         "status": {"type": "string", "enum": ["passed", "failed", "blocked"]}, "reason": {"type": "string"},
         "evidence": {"type": "array", "items": {"type": "object", "properties": {
             "type": {"type": "string", "enum": ["screenshot", "text"]}, "value": {"type": "string"}},
             "required": ["type", "value"]}}},
         "required": ["status", "reason", "evidence"]}},
]

_LINE = re.compile(r'^(\s*)- (\w+)(?: "((?:[^"\\]|\\.)*)")?')


class ToolError(Exception):
    pass


class HostLost(Exception):
    """The page is off the allowed hosts and could not be brought back."""


def _tree_lines(node: dict, depth: int = 0) -> list[str]:
    name = (node.get("name") or "").replace("\\", "\\\\").replace('"', '\\"')
    line = "  " * depth + f"- {node.get('role', 'generic')}" + (f' "{name}"' if name else "")
    return [line] + [l for c in node.get("children") or [] for l in _tree_lines(c, depth + 1)]


def _raw_snapshot(page) -> str:
    # aria_snapshot exists on newer Playwright; page.accessibility was removed there
    if hasattr(page, "locator"):
        for _ in range(2):
            try:
                return page.locator("body").aria_snapshot(timeout=ACTION_TIMEOUT_MS)
            except Exception:  # noqa: BLE001 -- retry once, then try the old API
                pass
    if hasattr(page, "accessibility"):
        return "\n".join(_tree_lines(page.accessibility.snapshot() or {}))
    return ""


def build_snapshot(page) -> tuple[str, dict]:
    """Aria text with an [eN] ref on each interactive line, and ref -> (role, name, nth among same role+name)."""
    refs: dict[str, tuple] = {}
    seen: dict[tuple, int] = {}
    out = []
    for line in _raw_snapshot(page).splitlines():
        m = _LINE.match(line)
        if m and m.group(2) in INTERACTIVE:
            role = m.group(2)
            name = m.group(3).replace('\\"', '"').replace("\\\\", "\\") if m.group(3) is not None else None
            k = seen.get((role, name), 0)
            seen[(role, name)] = k + 1
            ref = f"e{len(refs) + 1}"
            refs[ref] = (role, name, k)
            line = f"{line} [{ref}]"
        out.append(line)
    return "\n".join(out)[:SNAPSHOT_MAX], refs


def _locator(page, refs: dict, ref: str):
    if ref not in refs:
        raise ToolError(f"unknown ref {ref}: take a new snapshot")
    role, name, k = refs[ref]
    loc = page.get_by_role(role, name=name, exact=True) if name is not None else page.get_by_role(role)
    return loc.nth(k)


def _norm(text: str) -> str:
    return " ".join(str(text).split())


def _clean(text) -> str:
    return SENTINEL.sub("", str(text))


def _host_ok(url: str, allow_hosts) -> bool:
    return urlparse(url or "").hostname in set(allow_hosts)


def _same_page(url: str, target: str) -> bool:
    a, b = urlparse(url or ""), urlparse(target or "")
    return bool(b.netloc) and (a.scheme, a.netloc, a.path.rstrip("/")) == (b.scheme, b.netloc, b.path.rstrip("/"))


def _resolve_url(page_url: str, target: str, allow_hosts) -> str:
    if LOGOUT.search(target):
        raise ToolError("logging out is not allowed")
    u = urlparse(target)
    if not u.scheme and not u.netloc:
        return urljoin(page_url, target)
    if u.scheme in ("http", "https") and u.hostname in set(allow_hosts):
        return target
    raise ToolError(f"host not allowed: {u.hostname or target}")


def _est_in_tokens(system: str, messages: list) -> int:
    return (len(system) + len(json.dumps(messages, default=str))) // 3


def _blocks(resp) -> list[dict]:
    out = []
    for b in resp.content:
        if getattr(b, "type", "") == "tool_use":
            out.append({"type": "tool_use", "id": b.id, "name": b.name, "input": dict(b.input or {})})
        elif getattr(b, "type", "") == "text":
            out.append({"type": "text", "text": b.text})
    return out


def take_over(page, row: dict, error: str, screenshot: str | None, *, client, budget: Budget, out_dir, allow_hosts,
              clock=time.monotonic, max_s: float = 300, max_calls: int = 40, env=os.environ) -> dict:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    model = models.model_for("agent", env)
    rid = re.sub(r"[^A-Za-z0-9_-]", "_", str(row.get("id") or "row"))[:40]
    note = f"takeover {rid}"
    prior = {e.get("note") for e in budget.entries if e["stage"] == "agent" and e.get("note") != note}
    stage_cap = STAGE_CAPS["agent"] * (len(prior) + 1)
    row_info = {k: row.get(k) for k in ("id", "title", "steps", "expected", "conditions", "preconditions") if row.get(k)}
    system = PROMPT.format(row=_clean(json.dumps(row_info, indent=1)), error=_clean((error or "")[:1500]),
                           screenshot=_clean(screenshot or "(none)"))
    system_blocks = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
    create = getattr(client, "with_options", lambda **kw: client)(max_retries=0).messages.create
    messages: list = [{"role": "user", "content": "Start. Take a snapshot first."}]
    refs: dict = {}
    saved: dict[str, int] = {}  # screenshot path -> number of actions done when it was taken
    first_snapshot: list[str] = []  # the page as it was first seen: static text proves nothing
    seen: list[str] = []  # normalised text returned by snapshot/read_text in this take-over
    snap_results: list[dict] = []
    actions = 0
    calls, usd, start = 0, 0.0, clock()
    start_url = page.url

    def done(status, reason, evidence=()):
        return {"status": status, "reason": reason, "evidence": list(evidence), "calls": calls,
                "seconds": round(clock() - start, 1), "usd": round(usd, 4)}

    if not _host_ok(start_url, allow_hosts):  # nothing from an off-host page may reach the model
        return done(UNCLEAR, "page left the allowed hosts")

    keep_pages = {id(p) for p in getattr(getattr(page, "context", None), "pages", None) or []}

    def close_new_tabs() -> bool:
        closed = False
        for other in list(getattr(getattr(page, "context", None), "pages", None) or []):
            if other is not page and id(other) not in keep_pages:
                try:
                    other.close()
                    closed = True
                except Exception:  # noqa: BLE001 -- best effort
                    pass
        return closed

    def recover() -> bool:
        """Back on an allowed host: go back, else reopen the start page. True when a recovery was needed."""
        if _host_ok(page.url, allow_hosts):
            return False
        try:
            page.go_back(timeout=ACTION_TIMEOUT_MS)
        except Exception:  # noqa: BLE001 -- no history
            pass
        if not _host_ok(page.url, allow_hosts):
            try:
                page.goto(start_url, timeout=10000)
            except Exception:  # noqa: BLE001 -- checked below
                pass
        if not _host_ok(page.url, allow_hosts):
            raise HostLost("could not return to the allowed hosts")
        return True

    def guard_host() -> None:
        if recover():
            raise ToolError("left the allowed hosts")

    def run_tool(name: str, args: dict) -> str:
        nonlocal refs, actions
        if name in ("snapshot", "read_text"):
            recover()  # nothing is read from an off-host page
        if name == "snapshot":
            text, refs = build_snapshot(page)
            seen.append(_norm(text))
            if not first_snapshot:
                first_snapshot.append(_norm(text))
            return text
        if name in ("click", "fill", "press", "goto"):
            actions += 1
            if name == "click":
                if str(args.get("ref")) in refs and LOGOUT_NAME.search(refs[str(args.get("ref"))][1] or ""):
                    raise ToolError("logging out is not allowed")
                _locator(page, refs, str(args.get("ref"))).click(timeout=10000)
                out = "clicked"
            elif name == "fill":
                _locator(page, refs, str(args.get("ref"))).fill(str(args.get("text", "")), timeout=10000)
                out = "filled"
            elif name == "press":
                page.keyboard.press(str(args.get("key", "")))  # Playwright's keyboard.press has no timeout option
                out = "pressed"
            else:
                base = page.url if _host_ok(page.url, allow_hosts) else start_url
                url = _resolve_url(base, str(args.get("path", "")), allow_hosts)
                page.goto(url, timeout=30000)
                refs = {}
                out = f"opened {url}"
            guard_host()
            return out
        if name == "screenshot":
            safe = re.sub(r"[^A-Za-z0-9_-]", "_", str(args.get("name", "shot")))[:40] or "shot"
            path = str(out_dir / f"agent-{rid}-{safe}.png")
            page.screenshot(path=path, timeout=10000)
            saved[path] = actions
            return path
        if name == "read_text":
            text = str(_locator(page, refs, str(args.get("ref"))).inner_text(timeout=ACTION_TIMEOUT_MS))[:READ_MAX]
            seen.append(_norm(text))
            return text
        raise ToolError(f"unknown tool {name}")

    def check_verdict(v: dict) -> dict:
        status, reason = v.get("status"), str(v.get("reason") or "")
        close_new_tabs()
        evidence = [e for e in (v.get("evidence") or []) if isinstance(e, dict)]
        if not _host_ok(page.url, allow_hosts):
            return done(UNCLEAR, "page left the allowed hosts")
        if status == "blocked":
            reason = reason[:BLOCKED_REASON_MAX]
            return done(f"Skipped: agent blocked \u2013 {reason}" if reason else "Skipped: agent blocked", reason, evidence)
        body = _norm(page.inner_text("body", timeout=ACTION_TIMEOUT_MS))
        expected_words = {w.lower() for w in re.findall(r"[A-Za-z]{4,}", str(row.get("expected") or ""))}

        def not_static(value: str) -> bool:
            n = _norm(value)
            if not any(n in f for f in first_snapshot):
                return True
            return bool({w.lower() for w in re.findall(r"[A-Za-z]{4,}", n)} & expected_words)

        texts = [e for e in evidence if e.get("type") == "text" and len(_norm(e.get("value") or "")) >= MIN_EVIDENCE_CHARS
                 and any(_norm(e["value"]) in t for t in seen) and _norm(e["value"]) in body and not_static(e["value"])]
        shots = [e for e in evidence if e.get("type") == "screenshot" and saved.get(e.get("value")) == actions]
        if not texts:  # a picture alone proves neither a pass nor a bug
            return done(UNCLEAR, "verdict without evidence", evidence)
        return done(STATUS_MAP[status], reason, texts + shots)

    while True:
        if calls >= max_calls:
            return done(UNCLEAR, "agent limit: calls")
        left = max_s - (clock() - start)
        if left <= 0:
            return done(UNCLEAR, "agent limit: time")
        est = models.cost(model, _est_in_tokens(system, messages), MAX_OUT_TOKENS)
        if usd + est > STAGE_CAPS["agent"]:
            return done(UNCLEAR, "agent limit: cost")
        if not budget.can_spend("agent", est, stage_cap):
            return done(UNCLEAR, "AI budget reached")
        resp = create(model=model, max_tokens=MAX_OUT_TOKENS, system=system_blocks, tools=TOOLS, messages=copy.deepcopy(messages),
                      timeout=max(1.0, min(CALL_TIMEOUT_S, left)))
        spent = models.cost(model, resp.usage.input_tokens, resp.usage.output_tokens)
        usd += spent
        budget.add("agent", model, spent, note)
        blocks = _blocks(resp)
        messages.append({"role": "assistant", "content": blocks})
        uses = [b for b in blocks if b["type"] == "tool_use"]
        if not uses:
            return done(UNCLEAR, "agent stopped without a verdict")
        results = []
        for u in uses:
            if calls >= max_calls:
                return done(UNCLEAR, "agent limit: calls")
            if clock() - start > max_s:
                return done(UNCLEAR, "agent limit: time")
            calls += 1
            if u["name"] == "verdict":
                if u["input"].get("status") not in ("passed", "failed", "blocked"):
                    results.append({"type": "tool_result", "tool_use_id": u["id"],
                                    "content": "status must be passed, failed or blocked", "is_error": True})
                    continue
                return check_verdict(u["input"])
            tab_note = " (a new tab was closed)" if close_new_tabs() else ""
            try:
                content, is_err = run_tool(u["name"], u["input"]), False
            except ToolError as e:
                content, is_err = str(e), True
            except HostLost as e:
                return done(UNCLEAR, str(e))
            except Exception as e:  # noqa: BLE001 -- a failed page action is information for the model
                content, is_err = f"{type(e).__name__}: {str(e)[:300]}", True
            res = {"type": "tool_result", "tool_use_id": u["id"], "content": content + tab_note, "is_error": is_err}
            if u["name"] == "snapshot" and not is_err:
                for old in snap_results:
                    old["content"] = OLD_SNAPSHOT
                snap_results.append(res)
            results.append(res)
        messages.append({"role": "user", "content": results})


class _Cdp:
    def __init__(self, port: int):
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")

    @property
    def pages(self) -> list:
        return [p for c in self._browser.contexts for p in c.pages]

    def close(self) -> None:
        try:
            self._browser.close()  # on a CDP attach this only drops our connection
        finally:
            self._pw.stop()


def _connect(port: int):
    return _Cdp(port)


def _write_verdict(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _row_for(plan: dict, req: dict) -> dict:
    scenarios = (plan.get("plan") or plan).get("scenarios", [])
    row = next((dict(s) for s in scenarios if s.get("id") == req.get("id")), {})
    row.setdefault("id", req.get("id"))
    row.setdefault("title", req.get("title"))
    return row


def watch(dir, cdp_port: int, plan: dict, out_dir, allow_hosts, *, connect=_connect, client=None, budget: Budget,
          sleep=time.sleep, env=os.environ) -> None:
    dir, out_dir = Path(dir), Path(out_dir)
    while not (dir / "STOP").exists():
        for req_path in sorted(dir.glob("*.request.json")):
            verdict_path = req_path.with_name(req_path.name.replace(".request.json", ".verdict.json"))
            try:
                req = json.loads(req_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue  # still being written
            try:
                if json.loads(verdict_path.read_text(encoding="utf-8")).get("nonce") == req.get("nonce"):
                    continue  # already answered this request
            except (OSError, ValueError, AttributeError):
                pass
            try:
                if client is None:
                    from ticket_ci.planner import _default_client

                    client = _default_client(env)
                browser = connect(cdp_port)
                try:
                    page = next((p for p in browser.pages if _same_page(p.url, req.get("page_url"))), None)
                    if page is None:  # never guess another tab: it may be off-host
                        result = {"status": UNCLEAR, "reason": "take-over page not found", "evidence": [], "calls": 0,
                                  "seconds": 0, "usd": 0}
                    else:
                        result = take_over(page, _row_for(plan, req), req.get("error") or "", req.get("screenshot"),
                                           client=client, budget=budget, out_dir=out_dir, allow_hosts=allow_hosts, env=env)
                finally:
                    browser.close()
            except Exception as e:  # noqa: BLE001 -- the caller must always get an answer
                result = {"status": UNCLEAR, "reason": f"agent crashed: {type(e).__name__}: {str(e)[:200]}",
                          "evidence": [], "calls": 0, "seconds": 0, "usd": 0}
            _write_verdict(verdict_path, dict(result, nonce=req.get("nonce")))
        if (dir / "STOP").exists():
            break
        sleep(0.5)


def main(argv: list[str], env=os.environ) -> int:
    ap = argparse.ArgumentParser(prog="ticket_ci.browser_agent")
    ap.add_argument("--watch", required=True)
    ap.add_argument("--cdp", type=int, required=True)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cost", help="cost.json path (default <out>/cost.json)")
    ap.add_argument("--allow-host", action="append", default=[])
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        plan = {}
    budget = Budget.load(Path(a.cost) if a.cost else out / "cost.json", cap_from_env(env),
                         part=part_from_env(env))
    watch(Path(a.watch), a.cdp, plan, out, list(DEFAULT_ALLOW_HOSTS) + a.allow_host, budget=budget, env=env)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
