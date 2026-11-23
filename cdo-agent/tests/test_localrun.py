import json
from pathlib import Path

import pytest

from cdo_agent import localrun

pytestmark = pytest.mark.usefixtures("no_real_procs")

SPEC = "frontend:tmp-artifacts/cdo-fix/MES-1/check_mes_1.py"
LOCAL = {"command": ("pnpm", "--filter", "aw-web", "dev", "--port", "{port}"), "ready_path": "/", "timeout_s": 30}


class FakeServer:
    def __init__(self, exits=False):
        self.exits, self.terminated, self.killed, self.pid = exits, False, False, 4242

    def poll(self):
        return 1 if self.exits else None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.killed = True


class Env:
    """Fake spawner, probe, clock and check runner."""

    def __init__(self, tmp_path, results=None, answers_after=1, exits=False):
        self.server, self.spawned, self.probes, self.runs = FakeServer(exits), [], [], []
        self.answers_after, self.t = answers_after, 0.0
        self.results = results
        self.tmp = tmp_path

    def spawn(self, argv, cwd, env):
        self.spawned.append({"argv": list(argv), "cwd": str(cwd), "env": env})
        return self.server

    def probe(self, url):
        self.probes.append(url)
        return len(self.probes) >= self.answers_after

    def sleep(self, s):
        self.t += s

    def clock(self):
        return self.t

    def run(self, cmd, cwd=None, env=None, capture_output=True, text=True, timeout=None):
        import subprocess
        self.runs.append({"cmd": [str(c) for c in cmd], "cwd": cwd, "env": env})
        out = Path(env["CANARY_OUT_DIR"])
        out.mkdir(parents=True, exist_ok=True)
        if self.results is not None:
            (out / "results.json").write_text(json.dumps(self.results))
            (out / "after.png").write_bytes(b"png")
            (out / "run.webm").write_bytes(b"v")
        return subprocess.CompletedProcess(cmd, 0, stdout="check ran", stderr="")

    def go(self, port=4321, **kw):
        return localrun.run_local_check(
            worktree=self.tmp / "wt", local_run=LOCAL, spec=SPEC, key="MES-1", build="c" * 40, canary_root=self.tmp / "canary",
            out_dir=self.tmp / "out", timeout_s=60, run=self.run, spawn=self.spawn, probe=self.probe, sleep=self.sleep,
            clock=self.clock, port=port, **kw)


GOOD = {"stage": "local", "ticket_key": "MES-1", "build": "c" * 40, "passed": True}


def test_starts_the_app_waits_runs_the_check_against_localhost_and_stops_it(tmp_path):
    e = Env(tmp_path, GOOD, answers_after=3)
    r = e.go()
    assert r.ok and r.error == "" and len(e.probes) == 3 and e.probes[0] == "http://localhost:4321/"
    assert e.spawned[0]["argv"] == ["pnpm", "--filter", "aw-web", "dev", "--port", "4321"]
    assert e.spawned[0]["cwd"] == str(tmp_path / "wt") and e.spawned[0]["env"]["PORT"] == "4321"
    env = e.runs[0]["env"]
    assert (env["CANARY_STAGE"], env["CANARY_BASE_URL"], env["CANARY_BUILD"]) == ("local", "http://localhost:4321", "c" * 40)
    assert e.runs[0]["cmd"][-1].endswith("tmp-artifacts/cdo-fix/MES-1/check_mes_1.py")
    assert e.server.terminated
    assert sorted(p.name for p in r.evidence) == ["after.png", "run.webm"]


def test_a_server_that_never_answers_is_an_error_and_is_stopped(tmp_path):
    e = Env(tmp_path, GOOD, answers_after=10 ** 9)
    with pytest.raises(localrun.LocalRunError, match="did not answer"):
        e.go()
    assert e.server.terminated and e.runs == []


def test_a_server_that_exits_is_an_error(tmp_path):
    e = Env(tmp_path, GOOD, exits=True, answers_after=10 ** 9)
    with pytest.raises(localrun.LocalRunError, match="exited"):
        e.go()


def test_the_server_is_stopped_when_the_check_run_raises(tmp_path):
    e = Env(tmp_path, GOOD)
    e.run = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        e.go()
    assert e.server.terminated


@pytest.mark.parametrize("results,why", [
    ({**GOOD, "passed": False}, "did not pass"),
    ({**GOOD, "stage": "staging"}, "stage"),
    ({**GOOD, "ticket_key": "MES-2"}, "ticket"),
    ({**GOOD, "build": "d" * 40}, "build"),
    (None, "results.json"),
])
def test_only_a_passing_results_json_for_this_ticket_and_commit_counts(tmp_path, results, why):
    e = Env(tmp_path, results)
    r = e.go()
    assert not r.ok and why in r.error


def test_check_results_handles_unreadable_files(tmp_path):
    p = tmp_path / "results.json"
    p.write_text("{")
    assert "results.json" in localrun.check_results(p, "MES-1", "x")
    assert localrun.check_results(None, "MES-1", "x")


def test_free_port_is_a_usable_port():
    assert 1024 < localrun.free_port() < 65536


def test_stop_does_not_kill_process_groups_of_fakes():
    s = FakeServer()
    localrun.stop(s)
    assert s.terminated
