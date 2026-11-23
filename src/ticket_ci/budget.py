"""Shared AI spend budget, kept in cost.json so it carries across CI jobs."""

from __future__ import annotations

import json
import os
from pathlib import Path

STAGE_CAPS = {"plan": 3.0, "generate": 3.0, "agent": 0.60, "classify": 0.25, "summary": 1.0}
MAX_TAKEOVERS = 3
DEFAULT_CAP_USD = 9.0


def cap_from_env(env=os.environ) -> float:
    return float(env.get("QA_VALIDATE_CAP_USD") or DEFAULT_CAP_USD)


def part_from_env(env=os.environ) -> int | None:
    """The part (1 or 2) of a split validate run, None for a whole run."""
    value = str(env.get("QH_AI_PART") or "")
    return int(value) if value in ("1", "2") else None


class Budget:
    def __init__(self, path: Path, cap_usd: float, entries: list | None = None):
        self.path = Path(path)
        self.cap_usd = cap_usd
        self.entries: list[dict] = entries or []

    @classmethod
    def load(cls, path: Path, cap_usd: float, part: int | None = None) -> "Budget":
        """part: a split run. Both parts start from the same plan cost, so each may spend half of what the plan left."""
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            entries = [e for e in data["entries"] if isinstance(e, dict)]
        except (OSError, ValueError, KeyError, TypeError):
            entries = []  # missing or corrupt file: start empty
        if part:
            planned = sum(e["usd"] for e in entries if e.get("stage") == "plan")
            cap_usd = planned + max(cap_usd - planned, 0) / 2
        return cls(path, cap_usd, entries)

    @property
    def spent(self) -> float:
        return sum(e["usd"] for e in self.entries)

    def stage_spent(self, stage: str) -> float:
        return sum(e["usd"] for e in self.entries if e["stage"] == stage)

    def can_spend(self, stage: str, est_usd: float, stage_cap: float) -> bool:
        return self.spent + est_usd <= self.cap_usd and self.stage_spent(stage) + est_usd <= stage_cap

    def add(self, stage: str, model: str, usd: float, note: str = "") -> None:
        self.entries.append({"stage": stage, "model": model, "usd": usd, "note": note})
        self._write()

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps({"cap_usd": self.cap_usd, "entries": self.entries}, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
