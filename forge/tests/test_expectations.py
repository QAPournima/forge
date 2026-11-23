"""Every live canary scenario has an "Expected" line for the report."""

import re
from pathlib import Path

from ondemand.expectations import DEFAULT_PATH, load_expectations, missing_expectations

CANARY_TESTS = Path(__file__).resolve().parents[2] / "tests"


def test_lists_scenarios_without_an_expected_line():
    assert missing_expectations(["a", "b", "c"], {"a": "x", "c": "y"}) == ["b"]


def test_expectations_file_loads():
    expectations = load_expectations(DEFAULT_PATH)
    assert expectations and all(isinstance(v, str) and v for v in expectations.values())


def test_missing_file_gives_no_expectations(tmp_path):
    assert load_expectations(tmp_path / "none.yaml") == {}


def test_every_live_scenario_has_an_expected_line():
    names = {m for f in CANARY_TESTS.glob("*_live.py")
             for m in re.findall(r'"([a-z0-9_]+)": make_[a-z0-9_]+_scenario', f.read_text())}
    assert names, "no scenario names found in the canary live tests"
    assert missing_expectations(sorted(names), load_expectations()) == []
