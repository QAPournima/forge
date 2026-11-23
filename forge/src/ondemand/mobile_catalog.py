"""Behave command for one mobile catalog area. Login stays in the feature."""


def catalog_select(sources: list[dict]) -> str | None:
    for source in sources:
        if source.get("runner") == "phone" and source.get("select"):
            return source["select"]
    return None


def behave_command(select: str, platform: str) -> tuple[list[str], dict[str, str]]:
    return ["behave", "--tags", select], {"PLATFORM": platform, "ENVIRONMENT": "staging"}
