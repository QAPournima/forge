from datetime import date, datetime, timezone

from cdo_agent.budget import band, lower, record, spent_today


def test_spent_today_sums_only_today(tmp_path):
    p = tmp_path / "_costs.jsonl"
    record(p, key="MES-1", step="classify", model="haiku", effort=None, cost_usd=0.5,
           now=datetime(2026, 10, 6, 9, tzinfo=timezone.utc))
    record(p, key="MES-1", step="investigate", model="opus", effort="high", cost_usd=2.0,
           now=datetime(2026, 10, 6, 10, tzinfo=timezone.utc))
    record(p, key="MES-2", step="classify", model="haiku", effort=None, cost_usd=9.0,
           now=datetime(2026, 10, 5, 10, tzinfo=timezone.utc))
    assert spent_today(p, date(2026, 10, 6)) == 2.5
    assert spent_today(tmp_path / "missing.jsonl", date(2026, 10, 6)) == 0.0


def test_bands_and_lower():
    assert band(9.99, 20) == "normal"
    assert band(10, 20) == "lower_effort"
    assert band(15, 20) == "no_new_investigations"
    assert band(18, 20) == "blocked"
    assert [lower("high"), lower("medium"), lower("low")] == ["medium", "low", "low"]


def test_spent_today_skips_corrupt_lines(tmp_path, capsys):
    p = tmp_path / "_costs.jsonl"
    p.write_text('{"date": "2026-10-06", "cost_usd": 1.0}\n'
                 '{"date": broken\n'
                 '{"date": "2026-10-06", "cost_usd": "abc"}\n')
    assert spent_today(p, date(2026, 10, 6)) == 1.0
    err = capsys.readouterr().err
    assert "line 2" in err and "line 3" in err


def test_spent_today_skips_nan_and_negative_costs(tmp_path, capsys):
    p = tmp_path / "_costs.jsonl"
    p.write_text('{"date": "2026-10-06", "cost_usd": NaN}\n'
                 '{"date": "2026-10-06", "cost_usd": -2}\n'
                 '{"date": "2026-10-06", "cost_usd": 1.0}\n')
    assert spent_today(p, date(2026, 10, 6)) == 1.0
    err = capsys.readouterr().err
    assert "line 1" in err and "line 2" in err


def test_record_writes_route_and_usage_fields_and_old_lines_still_count(tmp_path):
    import json
    p = tmp_path / "_costs.jsonl"
    p.write_text('{"date": "2026-10-06", "cost_usd": 1.0, "step": "classify"}\n')   # old format
    record(p, key="MES-1", step="investigate", model="sonnet", effort="high", cost_usd=2.0,
           now=datetime(2026, 10, 6, 10, tzinfo=timezone.utc),
           extra={"route_reason": "default", "escalated": False, "budget_band": "normal",
                  "budget_decision": "allowed", "spent_before_usd": 1.0, "call_cap_usd": 4.0,
                  "input_tokens": 5, "model_usage": {"m": {}}, "num_turns": 3, "outcome": "ok"})
    last = json.loads(p.read_text().splitlines()[-1])
    assert last["route_reason"] == "default" and last["call_cap_usd"] == 4.0 and last["outcome"] == "ok"
    assert last["model_usage"] == {"m": {}} and last["cost_usd"] == 2.0 and last["step"] == "investigate"
    assert spent_today(p, date(2026, 10, 6)) == 3.0
