from pathlib import Path

from ondemand.mobile_results import scenario_result
from ondemand.report_builder import _scenario


def test_a_mobile_scenario_renders_its_screenshot_and_recording(tmp_path):
    shot = tmp_path / "screen.png"
    video = tmp_path / "screen.mp4"
    shot.write_bytes(b"png")
    video.write_bytes(b"mp4")
    result = scenario_result("Send an SMS", "pass", "screen.png", "screen.mp4")
    html = _scenario(result, tmp_path, tmp_path / "report", None, {}, None)
    assert "screen.png" in html and "screen.mp4" in html
