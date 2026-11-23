"""Scenario result the live page already renders, plus a screenshot and a recording."""

_STATUS = {"passed": "pass", "failed": "fail", "skipped": "skip", "pass": "pass", "fail": "fail", "skip": "skip"}


def scenario_result(name: str, status: str, screenshot: str, recording: str, reason: str | None = None) -> dict:
    shown = _STATUS.get(status, status)
    if reason and shown == "pass":
        shown = "fail"
    return {
        "scenario_name": name,
        "status": shown,
        "screenshot_path": screenshot,
        "video_path": recording,
        "error": reason,
    }
