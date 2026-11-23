import ast
import datetime
import json
import os
from pathlib import Path

import pytest

_TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "verify_fix_live_template.py"


def _load_find_repo_root():
    """Pull _find_repo_root out of the template without running the template (it launches a browser)."""
    tree = ast.parse(_TEMPLATE.read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_find_repo_root")
    ns = {"os": os}
    from frontend_test.validation_report import Evidence
    ns.setdefault("Evidence", Evidence)
    exec(compile(ast.Module([fn], []), str(_TEMPLATE), "exec"), ns)
    return ns["_find_repo_root"]


def test_env_root_wins(tmp_path):
    assert _load_find_repo_root()(str(tmp_path), str(tmp_path / "x")) == str(tmp_path / "x")


def test_walks_up_to_repo_root_from_any_depth(tmp_path):
    (tmp_path / "src" / "frontend_test").mkdir(parents=True)
    deep = tmp_path / "a" / "b" / "c"
    deep.mkdir(parents=True)
    assert _load_find_repo_root()(str(deep)) == str(tmp_path)


def test_raises_when_no_repo_found(tmp_path):
    with pytest.raises(RuntimeError, match="CANARY_REPO_ROOT"):
        _load_find_repo_root()(str(tmp_path))


def _load_run_setup(acs, out_dir=None, **extra):
    from frontend_test.validation_report import BLOCKED, AcResult
    tree = ast.parse(_TEMPLATE.read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run_setup")
    from frontend_test.validation_report import ValidationReport
    ns = {"acs": acs, "AcResult": AcResult, "BLOCKED": BLOCKED, "tested_on": "n/a", "AC_TITLES": {"AC1": "first", "AC2": "second"},
          "pytest": pytest, "ValidationReport": ValidationReport, "OUT_DIR": str(out_dir), "TICKET": "MES-000",
          "TICKET_TITLE": "t", "STAGE": "local", "APP": "storefront", "BUILD": "b", "MR_URL": "", "datetime": datetime, **extra}
    from frontend_test.validation_report import Evidence
    ns.setdefault("Evidence", Evidence)
    exec(compile(ast.Module([fn], []), str(_TEMPLATE), "exec"), ns)
    return ns["run_setup"]


def test_setup_error_blocks_every_ac_instead_of_failing_it(tmp_path):
    acs = []
    with pytest.raises(pytest.skip.Exception):
        _load_run_setup(acs, tmp_path)("the Numbers page", lambda: (_ for _ in ()).throw(TimeoutError("nav timed out")))
    assert [a.status for a in acs] == ["blocked", "blocked"]
    assert acs[0].actual == "BLOCKED, setup did not reach the Numbers page: TimeoutError: nav timed out"


def test_setup_error_ends_the_test_with_a_skip_that_keeps_the_reason(tmp_path):
    acs = []
    with pytest.raises(pytest.skip.Exception, match="BLOCKED, setup did not reach the Numbers page: TimeoutError: nav timed out"):
        _load_run_setup(acs, tmp_path)("the Numbers page", lambda: (_ for _ in ()).throw(TimeoutError("nav timed out")))
    assert [a.status for a in acs] == ["blocked", "blocked"]
    saved = json.loads((tmp_path / "results.json").read_text())  # blocked results are on disk before the skip
    assert [a["status"] for a in saved["acs"]] == ["blocked", "blocked"]


def test_setup_that_works_records_nothing():
    acs = []
    assert _load_run_setup(acs)("Home", lambda: None) is True and acs == []


def test_setup_error_closes_the_browser_before_the_skip(tmp_path):
    closed = []
    fake = lambda name: type("F", (), {"close": lambda self: closed.append(name)})()
    with pytest.raises(pytest.skip.Exception):
        _load_run_setup([], tmp_path, context=fake("context"), browser=fake("browser"))(
            "the Numbers page", lambda: (_ for _ in ()).throw(TimeoutError("nav timed out")))
    assert closed == ["context", "browser"]  # the video is finalized and nothing is left running


def test_setup_error_attaches_a_screenshot_of_where_it_stopped(tmp_path):
    acs, shots = [], []
    page = type("P", (), {"screenshot": lambda self, path, **k: (shots.append(path), Path(path).write_bytes(b"png"))})()
    with pytest.raises(pytest.skip.Exception):
        _load_run_setup(acs, tmp_path, page=page)("the Numbers page", lambda: (_ for _ in ()).throw(TimeoutError("t")))
    assert shots == [f"{tmp_path}/blocked.png"]
    assert all(a.evidence and a.evidence[0].path == shots[0] for a in acs)


def test_setup_error_saves_a_trace_and_points_to_it(tmp_path):
    acs, saved = [], []
    tracing = type("T", (), {"stop": lambda self, path=None: (saved.append(path), Path(path).write_bytes(b"zip"))})()
    context = type("C", (), {"tracing": tracing, "close": lambda self: None})()
    with pytest.raises(pytest.skip.Exception):
        _load_run_setup(acs, tmp_path, context=context)("the Numbers page", lambda: (_ for _ in ()).throw(TimeoutError("t")))
    assert saved == [f"{tmp_path}/blocked-trace.zip"]
    assert all(any(e.kind == "text" and "blocked-trace.zip" in e.text for e in a.evidence) for a in acs)


def test_template_starts_tracing_right_after_the_context():
    src = _TEMPLATE.read_text()
    assert "context.tracing.start(screenshots=True, snapshots=True)" in src
