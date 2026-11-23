"""The one phone plugged into this laptop. Tests use FakePhone."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Phone:
    platform: str  # "ios" or "android"
    name: str


class FakePhone:
    def __init__(self, phone: Phone | None):
        self.phone = phone

    def connected(self) -> Phone | None:
        return self.phone


def parse_adb_devices(text: str) -> list[str]:
    serials = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            serials.append(parts[0])
    return serials


def parse_xcdevice(payload: list) -> list[str]:
    names = []
    for item in payload:
        if not isinstance(item, dict) or item.get("simulator") or not item.get("available"):
            continue
        if item.get("platform") == "com.apple.platform.iphoneos":
            names.append(str(item.get("name") or "iPhone"))
    return names


def connected_phone(adb_text: str, xc_payload: list) -> Phone | None:
    """One ready phone. Two phones, or none, is not a single device the slot can hold."""
    androids = parse_adb_devices(adb_text)
    iphones = parse_xcdevice(xc_payload)
    if len(androids) == 1 and not iphones:
        return Phone("android", androids[0])
    if len(iphones) == 1 and not androids:
        return Phone("ios", iphones[0])
    return None
