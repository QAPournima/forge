import json

import pytest

from ticket_ci import budget


def test_cap_from_env():
    assert budget.cap_from_env({}) == 9.0
    assert budget.cap_from_env({"QA_VALIDATE_CAP_USD": "2.5"}) == 2.5


def test_stage_caps_and_takeovers():
    assert budget.STAGE_CAPS == {"plan": 3.0, "generate": 3.0, "agent": 0.60, "classify": 0.25, "summary": 1.0}
    assert budget.MAX_TAKEOVERS == 3


def test_refuses_over_run_cap(tmp_path):
    b = budget.Budget(tmp_path / "cost.json", 1.0)
    b.add("plan", "m", 0.9)
    assert b.can_spend("plan", 0.1, 3.0)
    assert not b.can_spend("plan", 0.2, 3.0)


def test_refuses_over_stage_cap(tmp_path):
    b = budget.Budget(tmp_path / "cost.json", 9.0)
    b.add("agent", "m", 0.5)
    assert b.stage_spent("agent") == pytest.approx(0.5)
    assert b.stage_spent("plan") == 0
    assert not b.can_spend("agent", 0.2, budget.STAGE_CAPS["agent"])
    assert b.can_spend("plan", 0.2, budget.STAGE_CAPS["plan"])


def test_load_add_load_keeps_entries(tmp_path):
    p = tmp_path / "cost.json"
    b = budget.Budget(p, 9.0)
    b.add("plan", "m1", 0.5, "first")
    b2 = budget.Budget.load(p, 9.0)
    b2.add("generate", "m2", 0.25)
    b3 = budget.Budget.load(p, 9.0)
    assert b3.spent == pytest.approx(0.75)
    data = json.loads(p.read_text())
    assert data["cap_usd"] == 9.0
    assert data["entries"][0] == {"stage": "plan", "model": "m1", "usd": 0.5, "note": "first"}
    assert len(data["entries"]) == 2


def test_corrupt_file_starts_empty(tmp_path):
    p = tmp_path / "cost.json"
    p.write_text("{not json")
    b = budget.Budget.load(p, 9.0)
    assert b.spent == 0
    b.add("plan", "m", 0.1)
    assert budget.Budget.load(p, 9.0).spent == pytest.approx(0.1)


def test_load_missing_file(tmp_path):
    assert budget.Budget.load(tmp_path / "none.json", 9.0).spent == 0


# ---- a split validate run: the two parts share what is left after the plan

def _plan_cost(tmp_path, usd=1.0):
    path = tmp_path / "cost.json"
    path.write_text(json.dumps({"cap_usd": 9.0, "entries": [{"stage": "plan", "model": "m", "usd": usd, "note": ""}]}))
    return path


def test_an_unsplit_run_keeps_the_full_remaining_budget(tmp_path):
    b = budget.Budget.load(_plan_cost(tmp_path), 9.0)
    assert b.cap_usd == 9.0 and b.cap_usd - b.spent == pytest.approx(8.0)


@pytest.mark.parametrize("part", [1, 2])
def test_each_part_gets_half_of_what_is_left_after_the_plan(tmp_path, part):
    b = budget.Budget.load(_plan_cost(tmp_path), 9.0, part=part)
    assert b.cap_usd - b.spent == pytest.approx(4.0)


def test_both_parts_and_the_plan_never_exceed_the_cap(tmp_path):
    total = 1.0
    for part in (1, 2):
        b = budget.Budget.load(_plan_cost(tmp_path), 9.0, part=part)
        while b.can_spend("summary", 0.5, 99):
            b.add("summary", "m", 0.5)
        total += b.spent - 1.0
    assert total <= 9.0


def test_the_part_budget_holds_in_every_stage_of_the_job(tmp_path):
    first = budget.Budget.load(_plan_cost(tmp_path), 9.0, part=1)
    first.add("generate", "m", 2.0)
    later = budget.Budget.load(first.path, 9.0, part=1)  # the verdict stage reloads the same cost.json
    assert later.cap_usd == 5.0 and later.spent == pytest.approx(3.0)


def test_part_from_env():
    assert budget.part_from_env({"QH_AI_PART": "2"}) == 2
    assert budget.part_from_env({"QH_AI_PART": ""}) is None and budget.part_from_env({}) is None
    assert budget.part_from_env({"QH_AI_PART": "x"}) is None
