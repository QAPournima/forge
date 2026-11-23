import json
from datetime import date

from cdo_agent import cost_report

TODAY = date(2026, 10, 7)


def _write(path, lines):
    path.write_text("\n".join(l if isinstance(l, str) else json.dumps(l) for l in lines) + "\n")


def _line(d, key, step, model, cost, **extra):
    return {"at": f"{d}T09:00:00+00:00", "date": d, "key": key, "step": step, "model": model, "effort": None,
            "cost_usd": cost, **extra}


def test_sums_by_step_model_and_ticket_for_the_period(tmp_path):
    p = tmp_path / "_costs.jsonl"
    _write(p, [_line("2026-10-07", "MES-1", "investigate", "sonnet", 1.0),
               _line("2026-10-07", "MES-1", "investigate_deep", "opus", 3.0, escalated=True),
               _line("2026-10-06", "MES-2", "classify", "haiku", 0.01),
               _line("2026-09-20", "MES-3", "investigate", "sonnet", 9.0)])   # outside 7 days
    r = cost_report.summarise(p, days=7, today=TODAY)
    assert r["total"] == 4.01 and r["calls"] == 3
    assert r["by_step"]["investigate_deep"] == {"cost": 3.0, "calls": 1}
    assert r["by_model"]["sonnet"]["cost"] == 1.0 and r["by_model"]["opus"]["calls"] == 1
    assert r["by_ticket"]["MES-1"]["cost"] == 4.0 and "MES-3" not in r["by_ticket"]


def test_days_one_means_today_only(tmp_path):
    p = tmp_path / "_costs.jsonl"
    _write(p, [_line("2026-10-07", "A", "classify", "haiku", 0.5), _line("2026-10-06", "B", "classify", "haiku", 0.5)])
    assert cost_report.summarise(p, days=1, today=TODAY)["total"] == 0.5


def test_old_and_broken_lines_are_skipped_without_failing(tmp_path):
    p = tmp_path / "_costs.jsonl"
    _write(p, [{"date": "2026-10-07", "key": "MES-1", "step": "investigate", "cost_usd": 2.0},   # no model, effort, at
               {"at": "2026-10-07T10:00:00+00:00", "key": "MES-1", "step": "rework", "model": "sonnet",
                "cost_usd": 1.0},                                                                # date only in `at`
               "not json", "[1, 2]", "", {"date": "2026-10-07", "cost_usd": "x"}, {"cost_usd": 1.0},
               {"date": "2026-10-07", "key": "K", "step": "s", "model": "m", "cost_usd": -1}])
    r = cost_report.summarise(p, days=7, today=TODAY)
    assert r["total"] == 3.0 and r["by_model"]["unknown"]["cost"] == 2.0 and r["skipped"] == 5


def test_missing_file_is_an_empty_report(tmp_path):
    r = cost_report.summarise(tmp_path / "nope.jsonl", days=7, today=TODAY)
    assert r["total"] == 0 and r["calls"] == 0


def test_main_prints_the_three_tables(tmp_path, capsys):
    p = tmp_path / "_costs.jsonl"
    _write(p, [_line(date.today().isoformat(), "MES-1", "investigate", "sonnet", 1.5, outcome="queued")])
    assert cost_report.main(["--days", "3", "--costs", str(p)]) == 0
    out = capsys.readouterr().out
    assert "By step" in out and "By model" in out and "By ticket" in out
    assert "investigate" in out and "sonnet" in out and "MES-1" in out and "$1.50" in out


def test_bad_days_is_refused(tmp_path, capsys):
    assert cost_report.main(["--days", "0", "--costs", str(tmp_path / "x")]) == 2
