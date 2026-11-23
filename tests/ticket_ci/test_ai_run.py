import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from frontend_test.runner import launch_browser
from frontend_test.scenarios import ai_check
from ticket_ci import ai_run
from ticket_ci.ai_run import Row

REPO = Path(__file__).resolve().parents[2]


class FakePage:
    def __init__(self, url="https://storefront.example.test/inbox"):
        self.url = url
        self.gotos = []
        self.shots = []
        self.timeouts = []

    def goto(self, url, **kw):
        self.gotos.append(url)
        self.url = url

    def screenshot(self, path=None, **kw):
        self.shots.append(path)
        Path(path).write_bytes(b"png")

    def set_default_timeout(self, ms):
        self.timeouts.append(ms)

    def set_default_navigation_timeout(self, ms):
        self.timeouts.append(ms)


def row(id, fn, needs=(), priority="P1"):
    return Row(id=id, title=f"title {id}", priority=priority, needs=list(needs), fn=fn)


def run(rows, tmp_path, page=None, **kw):
    page = page or FakePage()
    return ai_run.run_rows(lambda: page, rows, out_dir=tmp_path, **kw)


def ok(page):
    ai_check.check("done")


def test_pass_first_attempt(tmp_path):
    res = run([row("A", ok)], tmp_path)
    assert res[0]["status"] == "Passed"
    assert res[0]["how"] == "AI-written test"
    assert len(res[0]["attempts"]) == 1
    assert res[0]["attempts"][0]["error"] is None


def test_pass_on_retry(tmp_path):
    calls = []

    def flaky(page):
        calls.append(1)
        if len(calls) == 1:
            raise AssertionError("boom")

    res = run([row("A", flaky)], tmp_path)
    assert res[0]["status"] == "Passed on retry"
    assert len(res[0]["attempts"]) == 2
    assert "boom" in res[0]["attempts"][0]["error"]
    assert res[0]["attempts"][0]["screenshot"]


def test_fail_twice_at_check_is_pending_verdict(tmp_path):
    def bad(page):
        ai_check.check("x")
        raise AssertionError("wrong result")

    res = run([row("A", bad)], tmp_path)
    assert res[0]["status"] == "pending_verdict"
    assert res[0]["kind"] == "at_check"
    assert res[0]["attempts"][1]["reached"] is True


def test_reset_between_attempts(tmp_path):
    n = []

    def f(page):
        n.append(1)
        if len(n) == 1:
            ai_check.check("x")
        raise AssertionError("e")

    res = run([row("A", f)], tmp_path)
    assert res[0]["kind"] == "before_check"


def test_fail_before_check_without_takeover(tmp_path):
    def bad(page):
        raise RuntimeError("no button")

    res = run([row("A", bad)], tmp_path)
    assert res[0]["status"] == "pending_verdict"
    assert res[0]["kind"] == "before_check"


def test_takeover_verdict_used(tmp_path):
    def bad(page):
        raise RuntimeError("no button")

    seen = []

    def takeover(r, error, shot):
        seen.append((r.id, error, shot))
        return {"status": "Failed (product bug)", "reason": "button missing"}

    res = run([row("A", bad)], tmp_path, takeover=takeover)
    assert res[0]["status"] == "Failed (product bug)"
    assert res[0]["how"] == "AI agent"
    assert res[0]["reason"] == "button missing"
    assert seen[0][0] == "A" and "no button" in seen[0][1]


def test_fourth_takeover_refused(tmp_path):
    def bad(page):
        raise RuntimeError("x")

    count = []

    def takeover(r, e, s):
        count.append(r.id)
        return {"status": "Passed"}

    rows = [row(c, bad) for c in "ABCD"]
    res = run(rows, tmp_path, takeover=takeover)
    assert len(count) == 3
    assert res[3]["status"] == "pending_verdict"
    assert res[3]["kind"] == "before_check"
    assert res[3]["how"] == "AI-written test"


def test_timeout_counts_as_failure(tmp_path):
    def slow(page):
        time.sleep(0.3)
        page.goto("https://storefront.example.test/x")

    res = run([row("A", slow)], tmp_path, cap_s=0.1)
    assert res[0]["status"] == "pending_verdict"
    assert "timeout" in res[0]["attempts"][0]["error"].lower()
    assert not hasattr(ai_run, "signal")


def test_screenshot_after_failure_uses_5s_timeout(tmp_path):
    page = FakePage()
    seen = {}
    orig = page.screenshot

    def shot(path=None, **kw):
        seen.update(kw)
        orig(path=path)

    page.screenshot = shot

    def bad(p):
        raise RuntimeError("x")

    run([row("A", bad)], tmp_path, page=page)
    assert seen["timeout"] == 5000


def test_skipped_setup_entries_are_merged_into_results(tmp_path):
    sk = [{"id": "SETUP-2", "title": "c", "priority": "P0", "status": "Skipped: setup check not automated",
           "how": "By hand (limit)", "attempts": [], "evidence": []}]
    res = run([row("A", ok)], tmp_path, extra_entries=sk)
    data = json.loads((tmp_path / "ai_results.json").read_text())
    assert [e["id"] for e in data] == ["SETUP-2", "A"]
    assert len(res) == 1


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class Loc:
    """Stands in for a Playwright object."""
    __module__ = "playwright.sync_api._generated"

    def __init__(self, log):
        self.log = log

    def click(self, timeout=None):
        self.log.append(("click", timeout))

    def get_by_text(self, t):
        return Loc(self.log)


class Plain:
    def __init__(self):
        self.log = []
        self.defaults = []
        self.url = "https://x.test/"

    def set_default_timeout(self, ms):
        self.defaults.append(ms)

    def goto(self, url, timeout=None):
        self.log.append(("goto", timeout))

    def get_by_text(self, t):
        return Loc(self.log)


def test_deadline_call_after_deadline_raises_cap():
    c = Clock()
    p = ai_run._Deadline(Plain(), 10, c)
    p.goto("u")
    c.t = 10
    with pytest.raises(ai_run._Cap):
        p.goto("u")


def test_deadline_clamps_timeout_kwarg_and_default():
    c = Clock()
    raw = Plain()
    p = ai_run._Deadline(raw, 10, c)
    c.t = 7.5
    p.goto("u", timeout=30000)
    assert raw.log == [("goto", 2500)]
    assert raw.defaults[-1] == 2500
    p.goto("u", timeout=1000)
    assert raw.log[-1] == ("goto", 1000)


def test_deadline_wraps_returned_playwright_objects():
    c = Clock()
    raw = Plain()
    p = ai_run._Deadline(raw, 10, c)
    loc = p.get_by_text("a")
    assert isinstance(loc, ai_run._Deadline)
    loc.click(timeout=60000)
    assert raw.log == [("click", 10000)]
    c.t = 11
    with pytest.raises(ai_run._Cap):
        loc.click()


def test_scenario_except_exception_cannot_swallow_cap():
    c = Clock()
    p = ai_run._Deadline(Plain(), 1, c)
    c.t = 2
    swallowed = False
    with pytest.raises(ai_run._Cap):
        try:
            p.goto("u")
        except Exception:
            swallowed = True
    assert not swallowed


def test_expect_unwraps_proxy_and_clamps(monkeypatch):
    seen = {}

    class Assertion:
        def to_be_visible(self, timeout=None):
            seen["timeout"] = timeout

    def fake_expect(obj, message=None):
        seen["obj"] = obj
        return Assertion()

    monkeypatch.setattr(ai_check, "_pw_expect", fake_expect)
    c = Clock()
    p = ai_run._Deadline(Plain(), 10, c)
    loc = p.get_by_text("a")
    c.t = 6
    ai_check.expect(loc).to_be_visible(timeout=30000)
    assert isinstance(seen["obj"], Loc)
    assert seen["timeout"] == 4000
    ai_check.expect(loc).to_be_visible()
    assert seen["timeout"] == 4000
    c.t = 10
    with pytest.raises(ai_run._Cap):
        ai_check.expect(loc)


def test_requeue_order(tmp_path):
    order = []

    def a(page):
        order.append("A")
        if order.count("A") == 1:
            raise AssertionError("x")

    def b(page):
        order.append("B")

    res = run([row("A", a), row("B", b)], tmp_path)
    assert order == ["A", "B", "A"]
    assert [r["id"] for r in res] == ["A", "B"]
    assert res[0]["status"] == "Passed on retry"


def test_setup_failure_skips_dependents_only(tmp_path):
    def bad(page):
        raise RuntimeError("no line\nsecond line")

    ran = []

    def mk(i):
        return lambda page: ran.append(i)

    rows = [
        row("SETUP-1", bad, needs=["whatsapp_line"]),
        row("A", mk("A"), needs=["whatsapp_line", "sms_agent"]),
        row("B", mk("B"), needs=["sms_agent"]),
        row("C", mk("C")),
    ]
    res = {r["id"]: r for r in run(rows, tmp_path)}
    assert res["A"]["status"] == "Skipped: setup SETUP-1 did not pass (Failed)"
    assert res["A"]["attempts"] == []
    assert ran == ["B", "C"]
    assert res["B"]["status"] == "Passed"


def test_results_written_after_each_row(tmp_path):
    seen = {}

    def b(page):
        seen["data"] = json.loads((tmp_path / "ai_results.json").read_text())

    run([row("A", ok), row("B", b)], tmp_path)
    assert [r["id"] for r in seen["data"]] == ["A"]
    assert len(json.loads((tmp_path / "ai_results.json").read_text())) == 2


def test_leaving_the_app_host_navigates_back(tmp_path):
    page = FakePage("https://storefront.example.test/inbox")

    def wander(p):
        p.goto("https://evil.example.org/login")

    run([row("A", wander)], tmp_path, page=page)
    assert page.gotos == ["https://evil.example.org/login", "https://storefront.example.test/inbox"]


def test_same_host_no_navigation(tmp_path):
    page = FakePage()

    def move(p):
        p.goto("https://storefront.example.test/other")

    run([row("A", move)], tmp_path, page=page)
    assert page.gotos == ["https://storefront.example.test/other"]


def test_request_takeover_timeout(tmp_path):
    r = row("A", ok)
    out = ai_run.request_takeover(tmp_path, r, "err", "shot.png", "https://x.test/", timeout_s=0.3)
    assert out == {"status": "Unclear, needs a look", "reason": "agent did not answer"}
    req = json.loads((tmp_path / "A.request.json").read_text())
    assert req["id"] == "A" and req["error"] == "err" and req["page_url"] == "https://x.test/"


def test_request_takeover_reads_the_verdict_that_echoes_its_nonce(tmp_path, monkeypatch):
    def answer(_s):
        nonce = json.loads((tmp_path / "A.request.json").read_text())["nonce"]
        (tmp_path / "A.verdict.json").write_text(json.dumps({"status": "Passed", "nonce": nonce}))

    monkeypatch.setattr(ai_run.time, "sleep", answer)
    out = ai_run.request_takeover(tmp_path, row("A", ok), "e", "s", "u", timeout_s=2)
    assert out["status"] == "Passed"


def test_a_stale_verdict_is_deleted_and_never_used(tmp_path):
    (tmp_path / "A.verdict.json").write_text(json.dumps({"status": "Passed", "nonce": "old"}))
    out = ai_run.request_takeover(tmp_path, row("A", ok), "e", "s", "u", timeout_s=0.3)
    assert out == {"status": "Unclear, needs a look", "reason": "agent did not answer"}
    assert not (tmp_path / "A.verdict.json").exists()


def test_a_verdict_with_another_nonce_is_ignored(tmp_path, monkeypatch):
    def answer(_s):
        (tmp_path / "A.verdict.json").write_text(json.dumps({"status": "Passed", "nonce": "not-mine"}))

    monkeypatch.setattr(ai_run.time, "sleep", answer)
    out = ai_run.request_takeover(tmp_path, row("A", ok), "e", "s", "u", timeout_s=0.3)
    assert out["status"] == "Unclear, needs a look"


def test_each_request_carries_a_fresh_nonce(tmp_path):
    ai_run.request_takeover(tmp_path, row("A", ok), "e", "s", "u", timeout_s=0.1)
    first = json.loads((tmp_path / "A.request.json").read_text())["nonce"]
    ai_run.request_takeover(tmp_path, row("A", ok), "e", "s", "u", timeout_s=0.1)
    assert json.loads((tmp_path / "A.request.json").read_text())["nonce"] != first


def test_estimate_minutes():
    assert ai_run.estimate_minutes(10, 4) == 10 * 2 + 4 * 90 * 2 / 60 + 3 * 5
    assert ai_run.estimate_minutes(0, 1) == 3 + 5


def _write_gen(d, id, body="def scenario(page):\n    pass\n"):
    (d / f"{id}.py").write_text(f'"""{id} something."""\n\n{body}')


def test_load_scenarios_sorted_by_priority_then_id(tmp_path):
    for i in ("S2", "S1", "S3"):
        _write_gen(tmp_path, i)
    plan = {"plan": {"scenarios": [
        {"id": "S1", "title": "one", "priority": "P2", "needs": ["sms_agent"]},
        {"id": "S2", "title": "two", "priority": "P1", "needs": []},
        {"id": "S3", "title": "three", "priority": "P1", "needs": []},
    ], "setup": []}}
    rows = ai_run.load_scenarios(tmp_path, plan)
    assert [r.id for r in rows] == ["S2", "S3", "S1"]
    assert rows[2].needs == ["sms_agent"] and callable(rows[0].fn)


def test_setup_rows_only_when_file_exists(tmp_path):
    _write_gen(tmp_path, "SETUP-1")
    plan = {"plan": {"scenarios": [], "setup": [
        {"id": "SETUP-1", "check": "c1", "how": "h", "needs": ["sms_agent"]},
        {"id": "SETUP-2", "check": "c2", "how": "h", "needs": []},
    ]}}
    rows = ai_run.setup_rows(plan, tmp_path)
    assert [r.id for r in rows] == ["SETUP-1"]
    sk = ai_run.skipped_setup_entries(plan, tmp_path)
    assert [e["id"] for e in sk] == ["SETUP-2"]
    assert sk[0]["status"] == "Skipped: setup check not automated"


def test_load_scenarios_excludes_setup_files(tmp_path):
    _write_gen(tmp_path, "SETUP-1")
    _write_gen(tmp_path, "S1")
    plan = {"plan": {"scenarios": [{"id": "S1", "title": "t", "priority": "P1", "needs": []}], "setup": []}}
    assert [r.id for r in ai_run.load_scenarios(tmp_path, plan)] == ["S1"]


def test_check_file_skips_without_env_and_is_not_live_glob():
    env = {k: v for k, v in __import__("os").environ.items() if k != "QH_GENERATED_DIR"}
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/ai_scenarios_check.py", "-rs"],
        cwd=REPO, env={**env, "PYTHONPATH": str(REPO / "src")}, capture_output=True, text=True,
    )
    assert r.returncode in (0, 5), r.stdout + r.stderr
    assert "error" not in r.stdout.lower().replace("0 errors", "")
    assert "skipped" in r.stdout.lower()
    names = {p.name for p in (REPO / "tests").glob("*_live.py")} | {p.name for p in (REPO / "tests").glob("test_*.py")}
    assert "ai_scenarios_check.py" not in names


def test_launch_browser_cdp_port_adds_args():
    calls = []

    class Chromium:
        def launch(self, **kw):
            calls.append(kw)
            return object()

    class P:
        chromium = Chromium()

    launch_browser(P(), cdp_port=9333)
    assert calls[0]["channel"] == "chrome"
    assert "--remote-debugging-port=9333" in calls[0]["args"]
    assert "--remote-debugging-address=127.0.0.1" in calls[0]["args"]


def test_deadline_clamps_positional_wait_and_typing_delay():
    class Waits(Plain):
        def wait_for_timeout(self, ms):
            self.log.append(("wait", ms))

        def type(self, text, delay=0):
            self.log.append(("type", delay))

    c = Clock()
    raw = Waits()
    p = ai_run._Deadline(raw, 2, c)
    p.wait_for_timeout(60000)
    p.type("x", delay=60000)
    assert raw.log == [("wait", 2000), ("type", 2000)]


# ---- start state: app start URL before every row, one login per account, Settings Hub skipped

def test_every_row_starts_on_the_start_url_with_an_explicit_timeout(tmp_path):
    page = FakePage("https://elsewhere.example.test/x")
    seen = []
    rows = [row("A", lambda p: seen.append(page.url) or ok(p)), row("B", lambda p: seen.append(page.url) or ok(p))]
    calls = []
    page.goto = lambda url, **kw: (calls.append((url, kw)), setattr(page, "url", url))
    ai_run.run_rows(lambda: page, rows, out_dir=tmp_path, start_url="https://storefront.example.test")
    assert seen == ["https://storefront.example.test"] * 2
    assert calls == [("https://storefront.example.test", {"timeout": 30000})] * 2


def test_a_retry_also_starts_from_the_start_url(tmp_path):
    page = FakePage()
    attempts = []

    def flaky(p):
        attempts.append(page.url)
        if len(attempts) == 1:
            page.url = "https://storefront.example.test/dirty"
            raise AssertionError("x")
        ok(p)

    run([row("A", flaky)], tmp_path, page=page, start_url="https://storefront.example.test")
    assert attempts == ["https://storefront.example.test"] * 2


def test_the_containment_goto_has_an_explicit_timeout(tmp_path):
    page = FakePage("https://storefront.example.test/inbox")
    seen = []
    page.goto = lambda url, **kw: (seen.append(kw), setattr(page, "url", url))

    def leave(p):
        page.url = "https://external.example.test/"
        ok(p)

    run([row("A", leave)], tmp_path, page=page)
    assert seen == [{"timeout": ai_run.CONTAIN_TIMEOUT_MS}]


def test_rows_are_grouped_by_account_with_setup_first_and_each_group_logs_in_once(tmp_path):
    rows = [row("A", ok, needs=["whatsapp_line"]), row("B", ok), row("C", ok, needs=["aima"]), row("SETUP-1", ok, needs=["x"])]
    account_of = lambda r: "wa" if set(r.needs) & {"whatsapp_line", "aima"} else "sms"
    ordered = ai_run.order_by_account(rows, account_of)
    assert [r.id for r in ordered] == ["SETUP-1", "B", "A", "C"]  # sms (first seen: setup) then wa, order kept inside
    opened, closed, pages = [], [], {}

    def open_session(key):
        opened.append(key)
        pages[key] = FakePage()
        return pages[key], lambda: closed.append(key)

    sessions = ai_run.Sessions(open_session, account_of)
    res = ai_run.run_rows(None, ordered, out_dir=tmp_path, start_url="https://w.example.test", page_for=sessions.page_for)
    assert [r["status"] for r in res] == ["Passed"] * 4
    assert opened == ["sms", "wa"] and closed == ["sms"]  # a new context per account, old one closed
    assert pages["wa"].gotos and pages["sms"].gotos
    sessions.close()
    assert closed == ["sms", "wa"]


def test_plan_app_and_start_urls():
    assert ai_run.plan_app({"plan": {"triage": {"app": "overview"}}}) == "overview"
    assert ai_run.plan_app({"plan": {"triage": {"app": "storefront"}}}) == "storefront"
    assert ai_run.plan_app({}) == "storefront"
    assert ai_run.APP_URLS["storefront"] == "https://app.example.com"
    assert ai_run.APP_URLS["overview"] == "https://console.example.com"


def test_settings_hub_makes_every_ai_row_a_limit_skip():
    entries = ai_run.settings_hub_entries([row("S-01", ok), row("SETUP-1", ok)])
    assert [e["id"] for e in entries] == ["S-01", "SETUP-1"]
    assert all(e["how"] == "By hand (limit)" and e["status"].startswith(
        "Skipped: Won't be able to cover this validation due to a limitation not reachable by the QA AI agent (Settings Hub is not supported")
        for e in entries)


def test_the_takeover_wait_is_420_seconds_by_default():
    import inspect
    assert inspect.signature(ai_run.request_takeover).parameters["timeout_s"].default == 420


# ---- Qodo: the whole attempt, navigation included, fits the row cap

def test_the_start_url_navigation_never_waits_longer_than_the_cap(tmp_path):
    page = FakePage()
    calls = []
    page.goto = lambda url, **kw: (calls.append(kw["timeout"]), setattr(page, "url", url))
    ai_run.run_rows(lambda: page, [row("A", ok)], cap_s=10, out_dir=tmp_path, start_url="https://storefront.example.test")
    assert 0 < calls[0] <= 10000


def test_a_slow_start_navigation_leaves_the_scenario_only_the_time_that_is_left(tmp_path):
    import time as _time

    page = FakePage()
    page.goto = lambda url, **kw: (_time.sleep(0.3), setattr(page, "url", url))
    res = ai_run.run_rows(lambda: page, [row("A", lambda p: (p.goto("https://storefront.example.test/x"), ok(p)))], cap_s=0.2,
                          out_dir=tmp_path, start_url="https://storefront.example.test")
    assert "time cap" in res[0]["attempts"][0]["error"]


def test_the_containment_goto_after_an_attempt_is_short(tmp_path):
    page = FakePage("https://elsewhere.example.test/x")
    timeouts = []
    page.goto = lambda url, **kw: (timeouts.append(kw.get("timeout")), setattr(page, "url", url))
    ai_run.run_rows(lambda: page, [row("A", lambda p: ok(p))], out_dir=tmp_path, start_url="https://storefront.example.test")
    page.url = "https://elsewhere.example.test/y"
    timeouts.clear()
    ai_run.run_rows(lambda: page, [row("B", lambda p: (setattr(page, "url", "https://evil.example.test/"), ok(p)))],
                    out_dir=tmp_path)
    assert timeouts and all(t <= ai_run.CONTAIN_TIMEOUT_MS for t in timeouts)


# ---- which agent runs a row, and a row whose account has no credentials

def _td():
    from ticket_ci import testdata
    return testdata.load(REPO / "test-data" / "staging.yaml")


@pytest.mark.parametrize("needs,agent", [
    (["multi_waba"], 372164),
    (["multi_waba", "whatsapp_line"], 372164),
    (["whatsapp_line"], 289335),
    (["aima", "sms_agent"], 289335),
    (["sms_agent"], 46667),
    ([], 46667),
])
def test_the_agent_for_a_row_comes_from_its_needs(needs, agent):
    assert ai_run.agent_id_for(needs, _td()) == agent


def test_missing_agent_credentials_are_named():
    assert ai_run.missing_agent_env(372164, {}) == ["AGENT_372164_EMAIL", "AGENT_372164_PASSWORD"]
    assert ai_run.missing_agent_env(372164, {"AGENT_372164_EMAIL": "x"}) == ["AGENT_372164_PASSWORD"]
    assert ai_run.missing_agent_env(372164, {"AGENT_372164_EMAIL": "x", "AGENT_372164_PASSWORD": "y"}) == []


def test_a_row_whose_account_has_no_credentials_is_skipped_and_the_others_run(tmp_path):
    ran = []
    page = FakePage()

    def page_for(r):
        if "multi_waba" in r.needs:
            raise ai_run.DataLimit("AGENT_372164_EMAIL / AGENT_372164_PASSWORD are not set")
        return page

    rows = [row("A", lambda p: ran.append("A"), needs=["multi_waba"]), row("B", lambda p: ran.append("B"))]
    res = {r["id"]: r for r in ai_run.run_rows(None, rows, out_dir=tmp_path, page_for=page_for, start_url="https://w.example.test")}
    assert res["A"]["status"] == "Skipped: data limit – AGENT_372164_EMAIL / AGENT_372164_PASSWORD are not set"
    assert res["A"]["how"] == "By hand (limit)" and res["A"]["attempts"] == []
    assert res["B"]["status"] == "Passed" and ran == ["B"]


# ---- a setup row that did not pass gates the scenarios that share its needs

def test_a_setup_that_was_never_written_gates_its_scenarios(tmp_path):
    ran = []
    rows = [row("A", lambda p: ran.append("A"), needs=["whatsapp_line"]), row("B", lambda p: ran.append("B"), needs=["sms_agent"])]
    unrun = [("SETUP-1", {"whatsapp_line"}, "Skipped: setup check not automated")]
    res = {r["id"]: r for r in run(rows, tmp_path, unrun_setups=unrun)}
    assert res["A"]["status"] == "Skipped: setup SETUP-1 did not pass (Skipped: setup check not automated)"
    assert res["A"]["attempts"] == [] and ran == ["B"] and res["B"]["status"] == "Passed"


def test_a_setup_that_fails_both_attempts_gates_its_scenarios(tmp_path):
    def bad(page):
        raise RuntimeError("window closed")

    ran = []
    rows = [row("SETUP-1", bad, needs=["whatsapp_line"]), row("A", lambda p: ran.append("A"), needs=["whatsapp_line"])]
    res = {r["id"]: r for r in run(rows, tmp_path)}
    assert res["SETUP-1"]["status"] == "pending_verdict"
    assert res["A"]["status"] == "Skipped: setup SETUP-1 did not pass (Failed)" and ran == []


def test_a_setup_that_passes_gates_nothing(tmp_path):
    ran = []
    rows = [row("SETUP-1", ok, needs=["whatsapp_line"]), row("A", lambda p: ran.append("A"), needs=["whatsapp_line"])]
    res = {r["id"]: r for r in run(rows, tmp_path)}
    assert res["A"]["status"] == "Passed" and ran == ["A"]


def test_a_setup_skipped_for_missing_credentials_gates_its_scenarios(tmp_path):
    def page_for(r):
        if r.id.startswith("SETUP-"):
            raise ai_run.DataLimit("AGENT_372164_EMAIL not set")
        return FakePage()

    rows = [row("SETUP-1", ok, needs=["multi_waba"]), row("A", ok, needs=["multi_waba"])]
    res = {r["id"]: r for r in ai_run.run_rows(None, rows, out_dir=tmp_path, page_for=page_for, start_url="https://w.example.test")}
    assert res["A"]["status"].startswith("Skipped: setup SETUP-1 did not pass (Skipped: data limit")


def test_unrun_setups_lists_the_setup_rows_without_a_file(tmp_path):
    _write_gen(tmp_path, "SETUP-1")
    plan = {"plan": {"scenarios": [], "setup": [
        {"id": "SETUP-1", "check": "c1", "how": "h", "needs": ["sms_agent"]},
        {"id": "SETUP-2", "check": "c2", "how": "h", "needs": ["whatsapp_line"]},
    ]}}
    assert ai_run.unrun_setups(plan, tmp_path) == [("SETUP-2", {"whatsapp_line"}, "Skipped: setup check not automated")]


# ---- the runtime guard: a generated test cannot send the browser to another site

@pytest.mark.parametrize("url,rtype,allowed", [
    ("https://app.example.com/inbox", "document", True),
    ("https://auth.example.com/login", "document", True),
    ("https://anything.staging.example.com/x", "document", True),
    ("about:blank", "document", True),
    ("https://evil.example.com/steal", "document", False),
    ("https://staging.example.com.evil.example/x", "document", False),
    ("https://evil.example.com/pixel.png", "image", True),
    ("https://cdn.example.com/app.js", "script", True),
    ("https://evil.example.com/api", "fetch", True),
    ("data:text/html,hi", "document", False),
])
def test_only_staging_documents_may_load(url, rtype, allowed):
    assert ai_run.allow_request(url, rtype, "app.example.com") is allowed


@pytest.mark.parametrize("url,rtype,main,allowed", [
    ("https://evil.example.com/ad", "document", False, True),  # a third-party iframe document continues
    ("https://evil.example.com/", "document", True, False),  # a main-frame navigation to a foreign host aborts
    ("https://app.example.com/", "document", True, True),
])
def test_only_main_frame_navigations_are_blocked(url, rtype, main, allowed):
    assert ai_run.allow_request(url, rtype, "app.example.com", main) is allowed


class _Frame:
    def __init__(self, parent=None):
        self.parent_frame = parent


class _Req:
    def __init__(self, url, resource_type, nav=True, main=True):
        self.url, self.resource_type, self._nav = url, resource_type, nav
        self.frame = _Frame(None if main else _Frame())

    def is_navigation_request(self):
        return self._nav


class _Route:
    def __init__(self, req):
        self.request, self.done = req, None

    def abort(self):
        self.done = "abort"

    def continue_(self):
        self.done = "continue"


class _Context:
    def __init__(self):
        self.routes = []

    def route(self, pattern, handler):
        self.routes.append((pattern, handler))


def _decide(*reqs):
    ctx = _Context()
    ai_run.install_navigation_guard(ctx, "https://app.example.com/inbox")
    assert [p for p, _ in ctx.routes] == ["**/*"]
    routes = [_Route(r) for r in reqs]
    for r in routes:
        ctx.routes[0][1](r)
    return [r.done for r in routes]


def test_the_guard_is_installed_on_the_context_and_aborts_only_foreign_main_frame_navigations():
    got = _decide(
        _Req("https://evil.example.com/", "document"),
        _Req("https://app.example.com/", "document"),
        _Req("https://evil.example.com/a.png", "image", nav=False),
        _Req("https://evil.example.com/frame", "document", main=False),
    )
    assert got == ["abort", "continue", "continue", "continue"]


def test_a_request_the_guard_cannot_inspect_continues():
    class Broken:
        url = "https://evil.example.com/"
        resource_type = "document"

        def is_navigation_request(self):
            raise AttributeError("gone")

    assert _decide(Broken()) == ["continue"]
