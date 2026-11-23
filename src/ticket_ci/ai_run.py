"""Runs AI-written scenario functions in one logged-in browser session."""

from __future__ import annotations

import importlib.util
import json
import os
import time
import uuid
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from frontend_test.login import BASE_URL as STOREFRONT_URL
from frontend_test.scenarios import ai_check

OVERVIEW_URL = "https://console.example.com"

from .browser_agent import DEFAULT_ALLOW_HOSTS
from .budget import MAX_TAKEOVERS

PW_TIMEOUT_MAX_S = 30
NAV_TIMEOUT_MS = 30000
CONTAIN_TIMEOUT_MS = 10000
APP_URLS = {"storefront": STOREFRONT_URL, "overview": OVERVIEW_URL}
ADMIN_LIMIT = {"kind": "app", "reason": "Settings Hub is not supported by the AI runner yet"}
SETUP_PREFIX = "SETUP-"
UNCLEAR = "Unclear, needs a look"
BY_HAND_LIMIT = "By hand (limit)"
FIXED_AGENT_NEEDS = {"whatsapp_line", "aima"}


class DataLimit(Exception):
    """A row cannot run for lack of test data: it ends Skipped, not failed."""


def agent_id_for(needs, td) -> int:
    """The staging agent whose account fits a row's needs: multi-WABA first, then WhatsApp, else SMS (ids from test-data)."""
    needs = set(needs)
    if "multi_waba" in needs:
        pool = td.accounts_with("multi_waba")
    elif needs & FIXED_AGENT_NEEDS:
        pool = [a for a in td.accounts if set(a.kind) & needs & FIXED_AGENT_NEEDS and "multi_waba" not in a.kind]
    else:
        pool = td.accounts_with("sms_agent")
    return pool[0].agent_id


def missing_agent_env(agent_id: int, env=os.environ) -> list[str]:
    return [v for v in (f"AGENT_{agent_id}_EMAIL", f"AGENT_{agent_id}_PASSWORD") if not env.get(v)]


@dataclass
class Row:
    id: str
    title: str
    priority: str
    needs: list
    fn: Callable


_Cap = ai_check.CapExceeded


def _is_pw(value) -> bool:
    return type(value).__module__.startswith("playwright")


class _Deadline:
    """Wraps a Playwright object so every call after the deadline raises _Cap and every timeout is clamped to the time left."""

    _is_deadline_proxy = True

    def __init__(self, obj, deadline, clock=time.monotonic, page=None):
        d = object.__setattr__
        d(self, "_obj", obj)
        d(self, "_deadline", deadline)
        d(self, "_clock", clock)
        d(self, "_page", obj if hasattr(obj, "set_default_timeout") else page)

    def _unwrap(self):
        return self._obj

    def _remaining_ms(self) -> int:
        left = self._deadline - self._clock()
        if left <= 0:
            raise _Cap("Timeout: scenario exceeded its time cap")
        return max(1, int(left * 1000))

    def _wrap(self, value):
        if isinstance(value, (list, tuple)):
            return type(value)(self._wrap(v) for v in value)
        if _is_pw(value):
            return _Deadline(value, self._deadline, self._clock, self._page)
        return value

    def __getattr__(self, name):
        attr = getattr(self._obj, name)
        if not callable(attr):
            return self._wrap(attr)

        def call(*args, **kwargs):
            remaining = self._remaining_ms()
            if kwargs.get("timeout") is not None or "timeout" in kwargs:
                kwargs["timeout"] = min(kwargs["timeout"] or remaining, remaining)
            if name == "wait_for_timeout" and args:  # its duration is positional, not a timeout= keyword
                args = (min(args[0], remaining),) + args[1:]
            if kwargs.get("delay"):
                kwargs["delay"] = min(kwargs["delay"], remaining)
            if self._page is not None:
                self._page.set_default_timeout(remaining)
                if hasattr(self._page, "set_default_navigation_timeout"):
                    self._page.set_default_navigation_timeout(remaining)
            args = tuple(a._unwrap() if getattr(type(a), "_is_deadline_proxy", False) else a for a in args)
            return self._wrap(attr(*args, **kwargs))

        return call


def allow_request(url: str, resource_type: str, start_host: str, main_frame: bool = True) -> bool:
    """Only a main-frame navigation is held to staging; iframe documents and subresources always load."""
    if resource_type != "document" or not main_frame or url == "about:blank":
        return True
    host = urlparse(url).hostname or ""
    return host == start_host or host in DEFAULT_ALLOW_HOSTS or host.endswith(".staging.example.com")


def install_navigation_guard(context, start_url: str) -> None:
    """Once per context: abort a main-frame navigation outside staging, so a scenario cannot carry cookies to another site."""
    start_host = urlparse(start_url).hostname or ""

    def handler(route):
        try:
            req = route.request
            rtype = "document" if req.is_navigation_request() else req.resource_type
            ok = allow_request(req.url, rtype, start_host, req.frame.parent_frame is None)
        except Exception:  # noqa: BLE001 -- cannot tell: let the request through
            ok = True
        route.continue_() if ok else route.abort()

    context.route("**/*", handler)


def _import_fn(path: Path, id: str) -> Callable:
    spec = importlib.util.spec_from_file_location(f"qh_generated_{id.replace('-', '_')}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.scenario


def _plan_parts(plan: dict) -> dict:
    return plan.get("plan") or plan


def load_scenarios(generated_dir: Path, plan: dict) -> list[Row]:
    meta = {s["id"]: s for s in _plan_parts(plan).get("scenarios", [])}
    rows = []
    for path in sorted(Path(generated_dir).glob("*.py")):
        id = path.stem
        if id.startswith(SETUP_PREFIX):
            continue
        m = meta.get(id, {})
        rows.append(Row(id, m.get("title") or id, m.get("priority") or "P3", list(m.get("needs") or []), _import_fn(path, id)))
    return sorted(rows, key=lambda r: (r.priority, r.id))


def setup_rows(plan: dict, generated_dir: Path) -> list[Row]:
    rows = []
    for s in _plan_parts(plan).get("setup", []):
        path = Path(generated_dir) / f"{s['id']}.py"
        if path.is_file():
            rows.append(Row(s["id"], s.get("check") or s["id"], "P0", list(s.get("needs") or []), _import_fn(path, s["id"])))
    return rows


def skipped_setup_entries(plan: dict, generated_dir: Path) -> list[dict]:
    return [
        {"id": s["id"], "title": s.get("check") or s["id"], "priority": "P0",
         "status": "Skipped: setup check not automated", "how": "By hand (limit)", "attempts": [], "evidence": []}
        for s in _plan_parts(plan).get("setup", [])
        if not (Path(generated_dir) / f"{s['id']}.py").is_file()
    ]


def unrun_setups(plan: dict, generated_dir: Path) -> list[tuple[str, set, str]]:
    """(id, needs, status) of each setup check that has no generated file; they gate the scenarios like a failed one."""
    missing = {e["id"]: e["status"] for e in skipped_setup_entries(plan, generated_dir)}
    return [(s["id"], set(s.get("needs") or []), missing[s["id"]]) for s in _plan_parts(plan).get("setup", []) if s["id"] in missing]


def estimate_minutes(n_catalog_files: int, n_generated: int) -> float:
    return n_catalog_files * 2 + n_generated * 90 * 2 / 60 + min(3, n_generated) * 5


def plan_app(plan: dict) -> str:
    """The app the plan's triage names; Storefront when it names none."""
    app = ((_plan_parts(plan).get("triage") or {}).get("app")) or "storefront"
    return app if app in APP_URLS or app == "settings_hub" else "storefront"


def settings_hub_entries(rows: list[Row]) -> list[dict]:
    from .ai_verdict import BY_HAND, limit_status  # lazy: ai_verdict imports this module

    return [{"id": r.id, "title": r.title, "priority": r.priority, "status": limit_status(ADMIN_LIMIT), "how": BY_HAND,
             "attempts": [], "evidence": []} for r in rows]


def order_by_account(rows: list[Row], account_of: Callable) -> list[Row]:
    """Rows grouped by account (first seen first), setup checks first, original order kept inside a group."""
    first: dict = {}
    for r in sorted(rows, key=lambda r: not r.id.startswith(SETUP_PREFIX)):
        first.setdefault(account_of(r), len(first))
    return sorted(rows, key=lambda r: (not r.id.startswith(SETUP_PREFIX), first[account_of(r)]))


class Sessions:
    """One logged-in page at a time; a row that needs another account gets a fresh login in a new context."""

    def __init__(self, open_session: Callable, account_of: Callable):
        self._open, self._account_of = open_session, account_of  # open_session(account) -> (page, close)
        self._key, self._close, self.page = None, None, None

    def page_for(self, row: Row):
        key = self._account_of(row)
        if self.page is None or key != self._key:
            self.close()
            self.page, self._close = self._open(key)
            self._key = key
        return self.page

    def close(self) -> None:
        if self._close:
            self._close()
        self.page, self._close, self._key = None, None, None


# The agent answers within its own 360 s bound (the CI waits that long after STOP); 420 s covers it plus the hand-off.
def request_takeover(dir: Path, row: Row, error: str, screenshot: str | None, page_url: str, timeout_s: float = 420) -> dict:
    dir = Path(dir)
    dir.mkdir(parents=True, exist_ok=True)
    verdict = dir / f"{row.id}.verdict.json"
    request = dir / f"{row.id}.request.json"
    for stale in (request, verdict):  # an answer from an earlier run must never decide this one
        stale.unlink(missing_ok=True)
    nonce = uuid.uuid4().hex
    request.write_text(json.dumps(
        {"id": row.id, "title": row.title, "error": error, "screenshot": screenshot, "page_url": page_url, "nonce": nonce}),
        encoding="utf-8")
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            answer = json.loads(verdict.read_text(encoding="utf-8"))
            if isinstance(answer, dict) and answer.get("nonce") == nonce:
                return answer
        except (OSError, ValueError):
            pass
        left = deadline - time.monotonic()
        if left <= 0:
            return {"status": UNCLEAR, "reason": "agent did not answer"}
        time.sleep(min(0.5, left))


def _host(url: str) -> str:
    return urlparse(url or "").netloc


def _attempt(page, row: Row, cap_s: float, out_dir: Path, n: int, start_url: str = "") -> dict:
    ai_check.reset()
    ms = int(min(cap_s, PW_TIMEOUT_MAX_S) * 1000)
    page.set_default_timeout(ms)
    page.set_default_navigation_timeout(ms)
    start = time.monotonic()
    error = None
    try:
        if start_url:  # navigation spends the same cap as the scenario
            page.goto(start_url, timeout=max(1, min(NAV_TIMEOUT_MS, int((cap_s - (time.monotonic() - start)) * 1000))))
        row.fn(_Deadline(page, start + cap_s))
    except BaseException as e:  # noqa: BLE001 -- any failure of AI-written code is a failed attempt
        if isinstance(e, KeyboardInterrupt):
            raise
        error = f"{type(e).__name__}: {e}" if not isinstance(e, _Cap) else str(e)
    shot = None
    if error:
        path = Path(out_dir) / f"{row.id}-{n}.png"
        try:
            page.screenshot(path=str(path), full_page=True, timeout=5000)
            shot = str(path)
        except Exception:  # noqa: BLE001 -- a screenshot failure must not hide the real error
            pass
    return {"error": error, "screenshot": shot, "reached": ai_check.reached(), "seconds": round(time.monotonic() - start, 1)}


def save_results(out_dir: Path, entries: list[dict]) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "ai_results.json").write_text(json.dumps(entries, indent=2), encoding="utf-8")


def run_rows(page_factory, rows: list[Row], *, cap_s: float = 90, takeover=None, out_dir: Path, extra_entries=(),
             start_url: str = "", page_for=None, unrun_setups=()) -> list[dict]:
    """start_url: every row begins there (explicit timeout). page_for(row): the page for that row, e.g. its account's.
    unrun_setups: (id, needs, status) of setup checks that never ran; a scenario sharing their needs is skipped."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    page = page_factory() if page_for is None else None
    home = start_url or (page.url if page is not None else "")
    start_host = _host(home)
    entries = {r.id: {"id": r.id, "title": r.title, "priority": r.priority, "status": None,
                      "how": "AI-written test", "attempts": [], "evidence": []} for r in rows}
    failed_setups: list[tuple[str, set, str]] = [(sid, set(needs), status) for sid, needs, status in unrun_setups]
    takeovers = 0
    setups = [r for r in rows if r.id.startswith(SETUP_PREFIX)]
    groups = [setups, [r for r in rows if r not in setups]]  # setup checks settle first

    def save():
        save_results(out_dir, list(extra_entries) + [entries[r.id] for r in rows if entries[r.id]["status"]])

    for group in groups:
        queue = deque((r, 1) for r in group)
        while queue:
            row, n = queue.popleft()
            entry = entries[row.id]
            if n == 1:
                for sid, needs, status in failed_setups:
                    if needs & set(row.needs):
                        entry["status"] = f"Skipped: setup {sid} did not pass ({status})"
                        entry["how"] = BY_HAND_LIMIT
                        break
                if entry["status"]:
                    save()
                    continue
            if page_for is not None:
                try:
                    page = page_for(row)
                except DataLimit as e:
                    entry["status"], entry["how"] = f"Skipped: data limit – {e}", BY_HAND_LIMIT
                    if row.id.startswith(SETUP_PREFIX):
                        failed_setups.append((row.id, set(row.needs), entry["status"]))
                    save()
                    continue
            att = _attempt(page, row, cap_s, out_dir, n, start_url)
            entry["attempts"].append(att)
            if start_host and _host(page.url) != start_host:
                try:
                    page.goto(home, timeout=CONTAIN_TIMEOUT_MS)
                except Exception:  # noqa: BLE001 -- containment is best effort
                    pass
            if not att["error"]:
                entry["status"] = "Passed" if n == 1 else "Passed on retry"
            elif n == 1:
                queue.append((row, 2))
                continue
            elif att["reached"]:
                entry["status"], entry["kind"] = "pending_verdict", "at_check"
            elif takeover is not None and takeovers < MAX_TAKEOVERS:
                takeovers += 1
                try:
                    verdict = takeover(row, att["error"], att["screenshot"]) or {}
                except Exception as e:  # noqa: BLE001 -- a broken hand-off must not stop the run
                    verdict = {"status": UNCLEAR, "reason": f"take-over failed: {e}"}
                entry.update(verdict)
                entry["status"] = verdict.get("status") or UNCLEAR
                entry["how"] = "AI agent"
            else:
                entry["status"], entry["kind"] = "pending_verdict", "before_check"
            if row.id.startswith(SETUP_PREFIX) and entry["status"] not in ("Passed", "Passed on retry"):
                failed_setups.append((row.id, set(row.needs), "Failed" if entry["status"] == "pending_verdict" else entry["status"]))
            save()
    return [entries[r.id] for r in rows]
