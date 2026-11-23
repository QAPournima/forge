"""The local Qodo review: submit and collect with a fake process runner."""
import json
import subprocess

from cdo_agent import qodo
from cdo_agent.qodo import QodoResult


def cp(rc=0, out="", err=""):
    return subprocess.CompletedProcess([], rc, stdout=out, stderr=err)


class Runner:
    """Answers every call with the next canned result."""

    def __init__(self, *results):
        self.results, self.calls = list(results), []

    def __call__(self, cmd, cwd=None, env=None, **kw):
        self.calls.append({"cmd": [str(c) for c in cmd], "cwd": cwd})
        return self.results.pop(0)


SUBMIT = cp(0, "Analysing...\nnot json {\n" + json.dumps({"operation_id": "op-9"}) + "\n")
FINDING = {"title": "Null deref", "category": "bug", "action_level": "must_fix", "description": "x" * 400,
           "diff_reference": {"file_path": "src/a.ts", "start_line": 12}}


def sub(r, tmp_path):
    return qodo.submit(r, tmp_path / "wt", "b" * 40, {"summary": "s"}, "/bin/qodo", artifacts_dir=tmp_path / "art")


def coll(r, tmp_path):
    return qodo.collect(r, tmp_path / "wt", "/bin/qodo", "op-9")


def test_submit_parses_the_last_json_line_and_does_not_poll(tmp_path):
    r = Runner(SUBMIT)
    assert sub(r, tmp_path) == ("op-9", "") and len(r.calls) == 1
    cmd = r.calls[0]["cmd"]
    assert cmd[:4] == ["/bin/qodo", "review", "--base", "b" * 40] and "--async" in cmd and "--json" in cmd
    assert r.calls[0]["cwd"] == str(tmp_path / "wt")


def test_the_context_file_is_outside_the_worktree_and_holds_the_context(tmp_path):
    r = Runner(SUBMIT)
    sub(r, tmp_path)
    cmd = r.calls[0]["cmd"]
    file = cmd[cmd.index("--context-file") + 1]
    assert file.startswith(str(tmp_path / "art")) and json.loads(open(file).read()) == {"summary": "s"}


def test_a_failed_submit_or_one_without_an_operation_id_returns_an_error(tmp_path):
    assert sub(Runner(cp(1, "", "not logged in")), tmp_path) == ("", "not logged in")
    op, err = sub(Runner(cp(0, "plain text only")), tmp_path)
    assert op == "" and err


def test_collect_exit_2_is_running_and_exit_0_is_done(tmp_path):
    r = Runner(cp(2, json.dumps({"retry_after": 42})), cp(0, json.dumps({"findings": [FINDING]})))
    assert coll(r, tmp_path).status == "running"
    res = coll(r, tmp_path)
    assert res.status == "done" and len(res.findings) == 1 and res.operation_id == "op-9"
    assert r.calls[0]["cmd"] == ["/bin/qodo", "review", "status", "op-9", "--json"]


def test_collect_other_exit_is_a_failure_with_the_error_kept_short(tmp_path):
    res = coll(Runner(cp(1, "", "boom " * 200)), tmp_path)
    assert res.status == "failed" and res.operation_id == "op-9" and 0 < len(res.error) <= 300


def test_findings_parse_with_fallbacks_and_a_missing_diff_reference(tmp_path):
    body = {"result": {"findings": [FINDING, {"summary": "Only a summary", "category": "style"}],
                       "coverage_complete": False}}
    res = coll(Runner(cp(0, json.dumps(body, indent=2))), tmp_path)
    a, b = res.findings
    assert (a["title"], a["category"], a["action_level"], a["file"], a["line"]) == ("Null deref", "bug", "must_fix", "src/a.ts", 12)
    assert len(a["description"]) == 240
    assert b["title"] == "Only a summary" and b["file"] == "" and b["line"] is None
    assert res.coverage_complete is False


def test_review_section_for_each_status():
    assert qodo.review_section(QodoResult("disabled")) == ""
    assert qodo.review_section(QodoResult("done", "o", [], True)) == "*Local Qodo review*: no new findings (coverage complete)."
    assert "coverage incomplete" in qodo.review_section(QodoResult("done", "o", [], False))
    f = {"title": "T", "category": "bug", "action_level": "", "file": "a.ts", "line": 3, "description": "d"}
    g = {**f, "title": "U", "file": "", "line": None}
    text = qodo.review_section(QodoResult("done", "o", [f, g]))
    assert text.startswith("*Local Qodo review*: 2 findings (coverage unknown).\n") and "• [bug] T — `a.ts:3` — d" in text and "• [bug] U — d" in text
    t = qodo.review_section(QodoResult("failed", "o", error="gone"))
    assert t == "*Local Qodo review did not run*: gone. This is not a clean review."
    t = qodo.review_section(QodoResult("timeout", "o", error="did not finish in 10 min (operation o)"))
    assert t == "*Local Qodo review did not finish in 10 min (operation o).* This is not a clean review."
    assert qodo.review_section(QodoResult("running", "o")) == ""


def test_mr_line_for_each_status():
    assert qodo.mr_line(QodoResult("disabled")) == ""
    assert qodo.mr_line(QodoResult("done", findings=[])) == "Local Qodo review (before push): no new findings."
    assert qodo.mr_line(QodoResult("done", findings=[{}] * 7)) == "Local Qodo review (before push): 7 findings."
    assert qodo.mr_line(QodoResult("done", findings=[{}])) == "Local Qodo review (before push): 1 finding."
    assert qodo.mr_line(QodoResult("running", "o")) == "Local Qodo review (before push): still running at push."
    assert qodo.mr_line(QodoResult("failed", error="gone")) == "Local Qodo review (before push): did not run (gone)."


def test_build_context_limits():
    ctx = qodo.build_context("MES-1", "p" * 900, [f"b{i}" + "x" * 400 for i in range(12)], "https://j/MES-1")
    assert len(ctx["summary"]) == 600 and len(ctx["decisions"]) == 8 and all(len(d) <= 300 for d in ctx["decisions"])
    assert ctx["context_refs"] == [{"kind": "ticket", "url": "https://j/MES-1"}]
    assert qodo.build_context("K", "", ["a", "b"], "u")["summary"] == "a; b"


def test_real_cli_shape_coverage_in_meta_and_earlier_findings_still_open():
    data = {"findings": [], "meta": {"coverage": {"complete": True}},
            "finding_state": {"complete": True, "still_open": [{"title": "a"}, {"title": "b"}], "resolved": [{"title": "c"}]}}
    findings, cov = qodo._parse_findings(data)
    res = qodo.QodoResult("done", "op", findings, cov, still_open=qodo._still_open(data))
    assert cov is True
    assert qodo.review_section(res) == ("*Local Qodo review*: no new findings (coverage complete). "
                                        "2 earlier findings still open (not marked fixed or dismissed in Qodo).")
    assert qodo.mr_line(res) == "Local Qodo review (before push): no new findings, 2 earlier still open."


def test_unknown_coverage_is_not_reported_as_complete():
    assert "coverage unknown" in qodo.review_section(qodo.QodoResult("done", "op", [], None))
