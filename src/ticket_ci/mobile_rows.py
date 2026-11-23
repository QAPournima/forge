"""Route one mobile validate row to a Behave tag or one signed-in AI scenario."""

from dataclasses import dataclass


@dataclass(frozen=True)
class MobileRow:
    kind: str
    reason: str | None = None
    tag: str | None = None
    account_key: str | None = None


def route_row(row: dict, behave_tags: set[str], account_keys: list[str]) -> MobileRow:
    tag = row.get("test")
    if isinstance(tag, str) and tag in behave_tags:
        return MobileRow("behave", tag=tag)
    if len(account_keys) == 1:
        return MobileRow("ai", account_key=account_keys[0])
    named = row.get("account_key")
    if named in account_keys:
        return MobileRow("ai", account_key=named)
    return MobileRow("skipped", reason="No account key for this row.")
