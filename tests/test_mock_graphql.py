"""mock_graphql: operation matching, counting and answering, with fake route/request objects (no browser)."""

import json

import pytest

from frontend_test import mock_graphql as mg


class FakeRequest:
    def __init__(self, body=None, url="https://api.test/graphql", method="POST", headers=None):
        self.post_data = None if body is None else (body if isinstance(body, str) else json.dumps(body))
        self.url = url
        self.method = method
        self.headers = headers or {"origin": "https://app.test"}


class FakeRoute:
    def __init__(self, request):
        self.request = request
        self.fulfilled = None
        self.continued = False

    def fulfill(self, **kw):
        self.fulfilled = kw

    def continue_(self):
        self.continued = True


class FakePage:
    def __init__(self):
        self.routes = []
        self.ws_routes = []

    def route(self, glob, handler):
        self.routes.append((glob, handler))

    def unroute(self, glob, handler=None):
        self.routes.remove((glob, handler))

    def route_web_socket(self, glob, handler):
        self.ws_routes.append((glob, handler))

    def unroute_web_socket(self, glob, handler=None):
        self.ws_routes.remove((glob, handler))


class FakeWs:
    def __init__(self, url="wss://rt.test/socket"):
        self.url = url
        self.sent = []
        self.connected = False

    def connect_to_server(self):
        self.connected = True

    def send(self, message):
        self.sent.append(message)


def run(handler, request):
    route = FakeRoute(request)
    handler(route)
    return route


def body_of(route):
    return json.loads(route.fulfilled["body"])


def test_matching_operation_is_answered_and_variables_recorded():
    m = mg.GraphQLMock("CreateThing", {"data": {"x": 1}})
    h = mg.make_handler([m])
    r = run(h, FakeRequest({"operationName": "CreateThing", "variables": {"a": 1}}))
    assert body_of(r) == {"data": {"x": 1}}
    assert r.fulfilled["status"] == 200
    assert m.seen == [{"a": 1}]
    assert not r.continued


def test_unmatched_operation_continues():
    h = mg.make_handler([mg.GraphQLMock("CreateThing", {})])
    r = run(h, FakeRequest({"operationName": "Other"}))
    assert r.continued and r.fulfilled is None


def test_times_limits_then_passes_through():
    m = mg.GraphQLMock("Op", {"data": {}}, times=2)
    h = mg.make_handler([m])
    results = [run(h, FakeRequest({"operationName": "Op", "variables": {"n": n}})) for n in range(3)]
    assert [bool(r.fulfilled) for r in results] == [True, True, False]
    assert results[2].continued
    assert m.seen == [{"n": 0}, {"n": 1}]


def test_custom_status_and_cors_origin_echo():
    m = mg.GraphQLMock("Op", {"errors": []}, status=500)
    r = run(mg.make_handler([m]), FakeRequest({"operationName": "Op"}, headers={"origin": "https://app.test"}))
    assert r.fulfilled["status"] == 500
    assert r.fulfilled["headers"]["access-control-allow-origin"] == "https://app.test"


def test_first_mock_with_remaining_calls_wins():
    a = mg.GraphQLMock("Op", {"n": "a"}, times=1)
    b = mg.GraphQLMock("Op", {"n": "b"})
    h = mg.make_handler([a, b])
    assert body_of(run(h, FakeRequest({"operationName": "Op"}))) == {"n": "a"}
    assert body_of(run(h, FakeRequest({"operationName": "Op"}))) == {"n": "b"}


def test_batched_array_all_mocked_is_answered_as_array():
    a, b = mg.GraphQLMock("A", {"data": 1}), mg.GraphQLMock("B", {"data": 2})
    r = run(mg.make_handler([a, b]), FakeRequest([{"operationName": "A", "variables": {"x": 1}}, {"operationName": "B"}]))
    assert body_of(r) == [{"data": 1}, {"data": 2}]
    assert a.seen == [{"x": 1}] and b.seen == [{}]


def test_batched_array_partly_mocked_continues_untouched():
    a = mg.GraphQLMock("A", {"data": 1})
    r = run(mg.make_handler([a]), FakeRequest([{"operationName": "A"}, {"operationName": "Z"}]))
    assert r.continued and a.seen == []


def test_single_item_array_is_answered_as_array():
    a = mg.GraphQLMock("A", {"data": 1})
    r = run(mg.make_handler([a]), FakeRequest([{"operationName": "A"}]))
    assert body_of(r) == [{"data": 1}]


def test_get_request_matches_query_string():
    m = mg.GraphQLMock("Op", {"data": 1})
    url = "https://api.test/graphql?operationName=Op&variables=%7B%22k%22%3A2%7D"
    r = run(mg.make_handler([m]), FakeRequest(None, url=url, method="GET"))
    assert body_of(r) == {"data": 1}
    assert m.seen == [{"k": 2}]


@pytest.mark.parametrize("body", ["not json", "", None, {"query": "{a}"}, {"operationName": None}])
def test_unparseable_or_nameless_bodies_continue(body):
    r = run(mg.make_handler([mg.GraphQLMock("Op", {})]), FakeRequest(body))
    assert r.continued


def test_options_preflight_continues():
    r = run(mg.make_handler([mg.GraphQLMock("Op", {})]), FakeRequest(None, method="OPTIONS"))
    assert r.continued


def test_variables_missing_or_null_recorded_as_empty_dict():
    m = mg.GraphQLMock("Op", {})
    run(mg.make_handler([m]), FakeRequest({"operationName": "Op", "variables": None}))
    assert m.seen == [{}]


def test_handler_bug_never_hangs_request(monkeypatch):
    monkeypatch.setattr(mg, "operations_of", lambda request: 1 / 0)
    r = run(mg.make_handler([mg.GraphQLMock("Op", {})]), FakeRequest({"operationName": "Op"}))
    assert r.continued


def test_install_registers_route_with_glob():
    page = FakePage()
    mg.install_graphql_mocks(page, [mg.GraphQLMock("Op", {})])
    mg.install_graphql_mocks(page, [], url_glob="**/gql")
    assert [g for g, _ in page.routes] == ["**/graphql*", "**/gql"]


def test_push_ws_message_sends_json_to_captured_sockets_only_matching_glob():
    page = FakePage()
    mg.install_ws_hook(page, "**/*")
    (glob, handler), = page.ws_routes
    ws, other = FakeWs("wss://rt.test/socket"), FakeWs("wss://other.test/x")
    handler(ws)
    handler(other)
    assert ws.connected and other.connected  # real connection is kept
    assert mg.push_ws_message(page, {"event": "e", "n": 1}, url_glob="**/socket") == 1
    assert json.loads(ws.sent[0]) == {"event": "e", "n": 1}
    assert other.sent == []


def test_push_ws_message_without_hook_or_socket_raises_with_hint():
    page = FakePage()
    with pytest.raises(mg.WebSocketNotCaptured, match="install_ws_hook"):
        mg.push_ws_message(page, {"a": 1})
    assert len(page.ws_routes) == 1  # lazily installed for the next navigation
    with pytest.raises(mg.WebSocketNotCaptured):
        mg.push_ws_message(page, {"a": 1})
    assert len(page.ws_routes) == 1  # not installed twice


def test_install_ws_hook_is_idempotent():
    page = FakePage()
    mg.install_ws_hook(page)
    mg.install_ws_hook(page)
    assert len(page.ws_routes) == 1


def test_install_graphql_mocks_returns_remover_that_unroutes_exactly_that_route():
    page = FakePage()
    remove_a = mg.install_graphql_mocks(page, [mg.GraphQLMock("A", {})])
    mg.install_graphql_mocks(page, [], url_glob="**/gql")
    remove_a()
    assert [g for g, _ in page.routes] == ["**/gql"]
    remove_a()  # calling twice is harmless
    assert [g for g, _ in page.routes] == ["**/gql"]


def test_install_ws_hook_returns_remover_and_allows_reinstall():
    page = FakePage()
    remove = mg.install_ws_hook(page)
    assert mg.install_ws_hook(page) is not None  # idempotent call still returns a remover
    assert len(page.ws_routes) == 1
    remove()
    assert page.ws_routes == []
    mg.install_ws_hook(page)
    assert len(page.ws_routes) == 1
