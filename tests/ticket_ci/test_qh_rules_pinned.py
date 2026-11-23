"""QualityHub's copy of the validate rules must equal the ticket_ci ones."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "qualityhub" / "src"))

import pytest  # noqa: E402

from ondemand import ai_rules  # noqa: E402
from ticket_ci import ai_run, ai_verdict, qh_generate  # noqa: E402


@pytest.mark.parametrize("limit", [{"kind": "data", "reason": "no line"}, {"kind": "agent", "reason": "SMS"}, {}, None])
def test_limit_status_is_the_same_text(limit):
    assert ai_rules.limit_status(limit) == ai_verdict.limit_status(limit)


@pytest.mark.parametrize("files,ai", [(0, 0), (1, 1), (3, 4), (5, 12), (0, 20)])
def test_the_estimate_is_the_same(files, ai):
    assert ai_rules.estimate_minutes(files, ai) == ai_run.estimate_minutes(files, ai)


def test_the_split_matches_what_qh_generate_writes():
    rows = [{"id": f"S-0{i}", "priority": p} for i, p in enumerate(["P3", "P1", "P2", "P1", "P2", "P3", "P1"], 1)]
    rows.append({"id": "S-08", "priority": "P1", "test": "tests/x_live.py"})
    one, two = ai_rules.split_ai_rows(ai_rules.ai_rows(rows))
    assert [r["id"] for r in one] == [r["id"] for r in qh_generate.part_rows(rows, 1)]
    assert [r["id"] for r in two] == [r["id"] for r in qh_generate.part_rows(rows, 2)]
