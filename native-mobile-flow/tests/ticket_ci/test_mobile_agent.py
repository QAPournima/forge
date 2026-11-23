from ticket_ci.mobile_agent import Attempt, run_ai_scenario


def test_a_second_failure_is_handed_to_the_agent():
    failed = Attempt("fail", "button missing")
    assert run_ai_scenario([failed, failed], Attempt("pass"), 1.0).status == "pass"
    assert run_ai_scenario([failed, failed], Attempt("fail", "still missing"), 1.0).status == "fail"


def test_a_blocked_agent_skips_the_row():
    failed = Attempt("fail", "button missing")
    row = run_ai_scenario([failed, failed], None, 1.0)
    assert row.status == "skip" and "Agent" in row.reason


def test_the_budget_skips_the_row_before_it_runs():
    row = run_ai_scenario([Attempt("pass")], Attempt("pass"), 9.0)
    assert row.status == "skip" and "budget" in row.reason
