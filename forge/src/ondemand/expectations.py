"""The "Expected" line per canary scenario (expectations.yaml)."""

from pathlib import Path

import yaml

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "expectations.yaml"


def load_expectations(path: Path = DEFAULT_PATH) -> dict[str, str]:
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except FileNotFoundError:
        return {}
    return {str(k): str(v) for k, v in data.items()}


def missing_expectations(scenario_names: list[str], expectations: dict[str, str]) -> list[str]:
    return sorted(set(scenario_names) - set(expectations))
