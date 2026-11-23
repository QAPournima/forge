"""Phase 2 local live check (hydra): start the app from the fix worktree on a free port, run the ticket's check
against it, stop the app, and accept only a passing results.json for this ticket and commit.

The process spawner, the HTTP probe and the clock are injected, so tests start nothing.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from cdo_agent import validation


_POPEN = subprocess.Popen   # the class itself (isinstance below), kept apart from the spawner


class LocalRunError(Exception):
    pass


@dataclass
class LocalRun:
    ok: bool
    error: str = ""
    tail: str = ""
    results: Path | None = None
    evidence: list = field(default_factory=list)   # screenshots and videos the check wrote


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def spawn(argv, cwd, env):
    """Start the dev server in its own process group (so stop() can end its children too)."""
    return subprocess.Popen(argv, cwd=str(cwd), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)


def probe(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3) as r:   # noqa: S310 -- localhost only
            return r.status < 500
    except Exception:  # noqa: BLE001 -- not up yet
        return False


def stop(proc) -> None:
    if isinstance(proc, _POPEN):    # a real server: end its whole process group
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except Exception:  # noqa: BLE001 -- still running: kill it
        proc.kill()


def check_results(results, key: str, build: str) -> str | None:
    """None when results.json is a pass for this ticket on this commit, else why not."""
    if results is None:
        return "the check wrote no results.json"
    try:
        data = json.loads(Path(results).read_text())
    except (OSError, ValueError) as e:
        return f"I could not read the check's results.json ({e})"
    if data.get("stage") != "local":
        return f"results.json has stage {data.get('stage')!r}, not local"
    if data.get("ticket_key") != key:
        return f"results.json is for ticket {data.get('ticket_key')!r}, not {key}"
    if data.get("build") != build:
        return f"results.json is for build {data.get('build')!r}, not the fix commit {build[:8]}"
    if data.get("passed") is not True:
        return "the check did not pass"
    return None


def _wait_ready(proc, url: str, timeout_s: float, probe, sleep, clock) -> None:
    start = clock()
    while True:
        if proc.poll() is not None:
            raise LocalRunError(f"the app exited before it answered (exit {proc.poll()})")
        if probe(url):
            return
        if clock() - start > timeout_s:
            raise LocalRunError(f"the app did not answer on {url} within {int(timeout_s)}s")
        sleep(2)


def run_local_check(*, worktree, local_run: dict, spec: str, key: str, build: str, canary_root, out_dir, timeout_s: int,
                    run, spawn=spawn, probe=probe, sleep=time.sleep, clock=time.monotonic, port: int | None = None) -> LocalRun:
    port = port or free_port()
    argv = [str(a).replace("{port}", str(port)) for a in local_run["command"]]
    url = f"http://localhost:{port}"
    proc = spawn(argv, worktree, {**os.environ, "PORT": str(port)})
    try:
        _wait_ready(proc, url + str(local_run.get("ready_path", "/")), float(local_run.get("timeout_s", 180)), probe, sleep, clock)
        out = validation.run_check(spec, canary_root=canary_root, stage="local", base_url=url, out_dir=out_dir,
                                   mr_url="", build=build, timeout_s=timeout_s, run=run)
    finally:
        stop(proc)
    error = check_results(out.results, key, build)
    if error is None and not out.ok:
        error = f"the check exited with code {out.code}"
    files = sorted(p for p in Path(out_dir).glob("**/*") if p.suffix in (".png", ".webm", ".mp4"))
    return LocalRun(error is None, error or "", out.tail, out.results, files)
