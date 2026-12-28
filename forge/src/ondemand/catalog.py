"""The only suite this proof of concept is allowed to run."""

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml


# The Slack channel requests come from, set in .env. The defaults are placeholders.
REVIEW_CHANNEL_NAME = os.environ.get("SLACK_CHANNEL_NAME", "on-demand-testing")
REVIEW_CHANNEL_ID = os.environ.get("SLACK_CHANNEL", "C0000000000")

# Three QA runs share the web pool. A fourth stays queued until one finishes.
# A phone job still uses its own pool of one device.
QA_POOL_LIMIT = 3
SPEC_POOL_LIMIT = 3
WEB_POOL_LIMIT = QA_POOL_LIMIT
# Development agents run in parallel for every user. Unset means 2. A company
# raises FORGE_AGENT_LIMIT. 25 is the cap so CI is not given more jobs than that.
AGENT_LIMIT_DEFAULT = 2
AGENT_LIMIT_MAX = 25


def agent_limit(env: dict | None = None) -> int:
    """How many development tasks run at once. The next one waits for a free agent."""
    source = os.environ if env is None else env
    raw = str(source.get("FORGE_AGENT_LIMIT", "")).strip()
    if not raw:
        return AGENT_LIMIT_DEFAULT
    try:
        value = int(raw)
    except ValueError:
        return AGENT_LIMIT_DEFAULT
    if value < 1:
        return 1
    return min(value, AGENT_LIMIT_MAX)


STAGE_WORKER_ENV = {
    "requirements": "FORGE_REQUIREMENTS_WORKERS",
    "planning": "FORGE_PLANNING_WORKERS",
    "development": "FORGE_DEVELOPMENT_WORKERS",
    "review": "FORGE_REVIEW_WORKERS",
    "qa": "FORGE_QA_WORKERS",
    "reporting": "FORGE_REPORTING_WORKERS",
}


def stage_workers(stage: str, env: dict | None = None) -> int:
    """How many tasks one planet agent can run at once. QA defaults to the QA pool."""
    source = os.environ if env is None else env
    key = STAGE_WORKER_ENV.get(stage, "")
    raw = str(source.get(key, "")).strip() if key else ""
    if raw:
        try:
            value = int(raw)
        except ValueError:
            value = 1
        if value < 1:
            return 1
        return min(value, AGENT_LIMIT_MAX)
    if stage == "qa":
        return QA_POOL_LIMIT
    return agent_limit(source)
# Two transient failures are requeued. The third fails the request.
MAX_TRANSIENT_FAILURES = 2

# Storefront is the application that runs. The others are choices on the form.
APPLICATIONS = {
    "storefront": ("Storefront", ("web", "ios", "android", "desktop")),
    "overview": ("Overview", ("web",)),
    "settings-hub": ("Settings Hub", ("web",)),
    "amazon": ("Amazon", ("web",)),
    "google": ("Google", ("web",)),
    "apple": ("Apple", ("web",)),
    "netflix": ("Netflix", ("web",)),
}
ENVIRONMENTS = {"staging": "Staging", "production": "Production"}
PLATFORM_NAMES = {
    "web": ":globe_with_meridians: Web",
    "ios": ":iphone: iOS",
    "android": ":robot_face: Android",
    "desktop": ":desktop_computer: Desktop",
}
SOURCE_KEYS = {"web", "mobile", "desktop"}


def application_label(application_id: str | None) -> str:
    """The display name of the application under test."""
    named = APPLICATIONS.get(application_id or "")
    return named[0] if named else "Storefront"


def catalog_platform(platform: str) -> str:
    """iOS and Android share the catalog key `mobile`."""
    return "mobile" if platform in ("ios", "android") else platform


@dataclass(frozen=True)
class Suite:
    team_id: str
    team_name: str
    application_id: str
    application_name: str
    platform: str
    platform_name: str
    area_id: str
    area_name: str
    environment: str
    environment_name: str
    test_type: str
    test_type_name: str
    gitlab_project: str
    gitlab_ref: str
    pool: str


def canary_suite() -> Suite:
    return Suite(
        team_id="messaging",
        team_name="Northwind",
        application_id="storefront",
        application_name="Storefront",
        platform="web",
        platform_name="Web",
        area_id="messaging",
        area_name="Public shop",
        environment="staging",
        environment_name="Staging",
        test_type="full-messaging",
        test_type_name="Public shop",
        gitlab_project="example/group/checks",
        gitlab_ref="main",
        pool="web",
    )


CATALOG_PATH = Path(__file__).resolve().parents[2] / "catalog.yaml"
NOT_CONFIGURED_YET = "Not configured yet"


@dataclass(frozen=True)
class Area:
    id: str
    name: str
    sources: dict  # platform -> list of test sources

    def runnable_on(self, platform: str) -> bool:
        key = catalog_platform(platform)
        return any(source.get("runner") for source in self.sources.get(key, []))

    @property
    def runnable(self) -> bool:
        return any(self.runnable_on(platform) for platform in self.sources)


@lru_cache
def load_catalog(path: Path = CATALOG_PATH) -> dict:
    return yaml.safe_load(path.read_text())


def teams(catalog: dict) -> list[tuple[str, str, bool]]:
    """(id, name, runnable) for every team in the catalog."""
    return [(team_id, team["name"], any(area.runnable for app in team["applications"]
                                        for area in areas(catalog, team_id, app)))
            for team_id, team in catalog["teams"].items()]


def applications(catalog: dict, team_id: str) -> list[str]:
    return [app for app in catalog["teams"][team_id]["applications"] if app in APPLICATIONS]


def areas(catalog: dict, team_id: str, application: str) -> list[Area]:
    found = catalog["teams"][team_id]["applications"].get(application) or {}
    return [Area(area_id, spec["name"], {k: v for k, v in spec.items() if k in SOURCE_KEYS})
            for area_id, spec in found.items()]
