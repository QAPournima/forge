"""Reject a generated mobile scenario that is unsafe to run on the phone."""

import re

_SECRET = re.compile(r"\b(password|token|secret|api_key)\s*=\s*['\"]")
_OTHER = {"ios": "page_objects.android", "android": "page_objects.ios"}


def check_scenario(source: str, platform: str) -> str | None:
    if _SECRET.search(source):
        return "secret"
    lowered = source.lower()
    if "find_element" in source or "By." in source or "accessibility id" in lowered or "xpath" in lowered:
        return "raw locator"
    other = _OTHER.get(platform)
    if other and other in source:
        return "other platform"
    if f"page_objects.{platform}" not in source or "assert" not in source:
        return "no assertion"
    return None
