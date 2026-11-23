"""Answer chosen GraphQL operations inside the browser; everything else reaches the real backend.

Usage (a UI mock check, nothing real is changed by the mocked call):

    created = GraphQLMock("CreateThing", {"data": {"createThing": {"__typename": "Thing", "id": "1"}}}, times=1)
    failing = GraphQLMock("SendThing", {"data": {"sendThing": {"__typename": "GenericException", "message": "boom"}}})
    install_graphql_mocks(page, [created, failing])
    install_ws_hook(page)            # before page.goto, so the page's websocket is captured
    page.goto(url)
    ...click through the flow...
    assert created.seen == [{"input": {"name": "x"}}]   # variables of the answered calls
    push_ws_message(page, {"event": "status", "data": "{...}"})   # fake a pushed update

Matching is by operationName in the POST JSON body (also a batched array, or GET ?operationName=).
A mock answers its first `times` calls (None = always), then calls pass through to the real backend.
A batch is answered only when every operation in it has a mock, otherwise it goes through untouched.
"""

from __future__ import annotations

import fnmatch
import json
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import parse_qs, urlparse


@dataclass
class GraphQLMock:
    operation: str  # GraphQL operationName to answer, e.g. "CreateTemplate"
    response: dict  # full JSON body returned, e.g. {"data": {...}}
    status: int = 200
    times: int | None = None  # answer only the first N matching calls; None = always
    seen: list = field(default_factory=list)  # request variables of answered calls (for asserts)

    def available(self) -> bool:
        return self.times is None or len(self.seen) < self.times


class WebSocketNotCaptured(RuntimeError):
    pass


def operations_of(request) -> tuple[list[dict], bool]:
    """Return ([{"op": name|None, "variables": dict}], is_batch) for a Playwright request."""
    if (request.method or "").upper() == "GET":
        q = parse_qs(urlparse(request.url).query)
        raw_vars = (q.get("variables") or ["{}"])[0]
        try:
            variables = json.loads(raw_vars) or {}
        except ValueError:
            variables = {}
        return [{"op": (q.get("operationName") or [None])[0], "variables": variables}], False
    raw = request.post_data
    if not raw:
        return [], False
    body = json.loads(raw)
    items = body if isinstance(body, list) else [body]
    ops = [{"op": i.get("operationName"), "variables": i.get("variables") or {}} for i in items if isinstance(i, dict)]
    return ops, isinstance(body, list)


def _pick(mocks: list[GraphQLMock], op: str | None, taken: dict) -> GraphQLMock | None:
    if not op:
        return None
    for m in mocks:
        if m.operation == op and (m.times is None or len(m.seen) + taken.get(id(m), 0) < m.times):
            return m
    return None


def make_handler(mocks: list[GraphQLMock]):
    """The route handler; separate from install_graphql_mocks so tests can call it with fakes."""

    def handle(route):
        request = route.request
        try:
            if (request.method or "").upper() == "OPTIONS":
                return route.continue_()
            ops, is_batch = operations_of(request)
            taken: dict = {}
            picked = []
            for item in ops:
                m = _pick(mocks, item["op"], taken)
                if m is None:
                    return route.continue_()  # unknown op in the request: let the real backend answer all of it
                taken[id(m)] = taken.get(id(m), 0) + 1
                picked.append((m, item["variables"]))
            if not picked:
                return route.continue_()
            for m, variables in picked:
                m.seen.append(variables)
            bodies = [m.response for m, _ in picked]
            origin = (getattr(request, "headers", None) or {}).get("origin") or "*"
            status = picked[0][0].status
            return route.fulfill(
                status=status,
                content_type="application/json",
                headers={"access-control-allow-origin": origin, "access-control-allow-credentials": "true"},
                body=json.dumps(bodies if is_batch else bodies[0]),
            )
        except Exception:  # noqa: BLE001 -- a bug here must never hang a real request
            return route.continue_()

    return handle


def install_graphql_mocks(page, mocks: list[GraphQLMock], url_glob: str = "**/graphql*") -> Callable[[], None]:
    """Answer matching GraphQL requests from mocks. Returns a remover: call it in a `finally` so the mocks do not
    leak into later steps of the same page (it unroutes exactly this handler; calling it twice is harmless)."""
    handler = make_handler(mocks)
    page.route(url_glob, handler)
    removed = []

    def remove() -> None:
        if not removed:
            removed.append(True)
            page.unroute(url_glob, handler)

    return remove


def _sockets(page) -> list:
    if not hasattr(page, "_canary_ws"):
        page._canary_ws = []
    return page._canary_ws


def install_ws_hook(page, url_glob: str = "**/*") -> Callable[[], None]:
    """Capture the page's websockets (real connection kept) so push_ws_message can inject messages.

    Playwright only sees sockets opened after page.route_web_socket is registered: call this before page.goto.
    Returns a remover: call it in a `finally` to unroute the hook (a later install_ws_hook then installs a new one).
    Installing twice on one page keeps the first hook; the second call returns the same remover.
    """
    existing = getattr(page, "_canary_ws_remove", None)
    if existing is not None:
        return existing
    sockets = _sockets(page)

    def handler(ws):
        sockets.append(ws)
        ws.connect_to_server()

    page.route_web_socket(url_glob, handler)
    page._canary_ws_hooked = True

    def remove() -> None:
        if getattr(page, "_canary_ws_remove", None) is remove:
            page.unroute_web_socket(url_glob, handler)
            page._canary_ws_hooked = False
            page._canary_ws_remove = None

    page._canary_ws_remove = remove
    return remove


def push_ws_message(page, payload: dict, url_glob: str = "**/*") -> int:
    """Deliver payload (JSON) to the page as if the server pushed it; returns how many sockets got it."""
    hooked_before = getattr(page, "_canary_ws_hooked", False)
    install_ws_hook(page)
    targets = [ws for ws in _sockets(page) if fnmatch.fnmatch(ws.url, url_glob)]
    if not targets:
        hint = "" if hooked_before else " (hook was not installed yet: it is now, reload the page)"
        raise WebSocketNotCaptured(
            f"no captured websocket matches {url_glob!r}; call install_ws_hook(page) before page.goto{hint}"
        )
    message = json.dumps(payload)
    for ws in targets:
        ws.send(message)
    return len(targets)
