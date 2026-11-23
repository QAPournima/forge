"""Scenario catalog: one entry per live test, used to pick regression and smoke runs."""

from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Scenario:
    id: str
    app: str
    title: str
    test: str
    tags: tuple[str, ...] = ()
    code_paths: tuple[str, ...] = ()
    needs: tuple[str, ...] = ()
    smoke: bool = False
    confidence: str = "low"  # "high" only where the code_paths dirs were checked against the feature
    requires_env: str | None = None  # env var that must be set for the test to run


@dataclass
class Catalog:
    scenarios: list[Scenario] = field(default_factory=list)

    def by_id(self, id: str) -> Scenario:
        for s in self.scenarios:
            if s.id == id:
                return s
        raise KeyError(id)

    def ids(self) -> set[str]:
        return {s.id for s in self.scenarios}

    def match_paths(self, changed_files: list[str], repo: str) -> list[Scenario]:
        """Scenarios whose `repo:glob` code_paths match any changed file in that repo."""
        out = []
        for s in self.scenarios:
            globs = [cp.split(":", 1)[1] for cp in s.code_paths if cp.split(":", 1)[0] == repo]
            if any(fnmatchcase(f, g) for f in changed_files for g in globs):
                out.append(s)
        return out

    def smoke(self, app: str) -> list[Scenario]:
        return [s for s in self.scenarios if s.smoke and s.app == app]


def load(path) -> Catalog:
    raw = yaml.safe_load(Path(path).read_text()) or {}
    return Catalog(
        scenarios=[
            Scenario(
                id=e["id"],
                app=e["app"],
                title=e["title"],
                test=e["test"],
                tags=tuple(e.get("tags") or ()),
                code_paths=tuple(e.get("code_paths") or ()),
                needs=tuple(e.get("needs") or ()),
                smoke=bool(e.get("smoke", False)),
                confidence=e.get("confidence", "low"),
                requires_env=e.get("requires_env"),
            )
            for e in raw.get("scenarios") or []
        ]
    )
