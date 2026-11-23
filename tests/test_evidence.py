"""Unit tests for evidence.py -- marking findings on screenshots.

Box/label math is pure and tested directly; annotate_png gets one real
browser render on a tiny generated PNG (bundled Chromium, no network)."""

import base64
import struct
import zlib
from pathlib import Path

from playwright.sync_api import sync_playwright

from frontend_test.evidence import (
    LABEL_WIDTH,
    browser_label,
    Mark,
    annotate_png,
    annotation_html,
    label_position,
    mark_for_box,
)

VIEWPORT = {"width": 1440, "height": 900}


def test_box_inside_viewport_is_kept_as_is():
    mark = mark_for_box({"x": 100, "y": 200, "width": 50, "height": 20}, "row", VIEWPORT)
    assert (mark.x, mark.y, mark.w, mark.h, mark.dashed, mark.label) == (100, 200, 50, 20, False, "row")


def test_box_partly_outside_is_clamped_and_dashed():
    mark = mark_for_box({"x": 1400, "y": 10, "width": 100, "height": 30}, "Actions", VIEWPORT)
    assert mark.x == 1400 and mark.x + mark.w <= 1440
    assert mark.dashed is True
    assert mark.label.endswith("(partly off-screen)")


def test_box_fully_outside_right_edge_is_pinned_to_the_edge():
    mark = mark_for_box({"x": 1500, "y": 300, "width": 24, "height": 24}, "button", VIEWPORT)
    assert mark.x + mark.w == 1440 and mark.w > 0
    assert mark.dashed is True
    assert mark.label.endswith("(off-screen)")


def test_label_goes_below_the_box_when_there_is_room():
    x, y = label_position(Mark(100, 200, 50, 20, "a"), VIEWPORT)
    assert y > 220 and x == 94


def test_label_moves_off_another_box_it_would_cover():
    mark = Mark(600, 100, 300, 40, "first")
    other_box_just_below = (590, 140, 320, 120)
    x, y = label_position(mark, VIEWPORT, avoid=[other_box_just_below])
    _, h = 0, 40
    assert not (590 < x + 200 and x < 910 and 140 < y + h and y < 260)


def test_labels_in_rendered_html_do_not_sit_on_the_other_mark():
    import re
    marks = [Mark(640, 90, 300, 40, "Caption sent as its own text message"),
             Mark(680, 180, 300, 60, "Recipient's auto-reply quotes the caption back")]
    html = annotation_html(b"x", marks, "t", VIEWPORT)
    tops = [(float(a), float(b)) for a, b in re.findall(r'class="tag" style="left:([\d.]+)px;top:([\d.]+)px', html)]
    first_x, first_y = tops[0]
    assert not (first_y < 180 + 66 and first_y + 37 > 174 and first_x < 986 and first_x + 330 > 674)


def test_label_goes_above_the_box_near_the_bottom():
    _, y = label_position(Mark(100, 860, 50, 30, "a"), VIEWPORT)
    assert y < 860


def test_label_x_is_clamped_so_the_label_stays_on_screen():
    long_label = "The Actions button is drawn here, under the Test messaging panel, so a click misses it"
    x, _ = label_position(Mark(1400, 100, 30, 20, long_label), VIEWPORT)
    assert x + LABEL_WIDTH <= 1440


def test_annotation_html_numbers_each_mark_and_shows_the_title():
    html = annotation_html(b"PNGDATA", [Mark(10, 10, 5, 5, "one"), Mark(50, 50, 5, 5, "two", dashed=True)], "My finding", VIEWPORT)
    assert ">1</text>" in html and ">2</text>" in html
    assert "My finding" in html
    assert "stroke-dasharray" in html
    assert base64.b64encode(b"PNGDATA").decode() in html
    assert "one" in html and "two" in html


def _tiny_png(path: Path, w: int = 40, h: int = 30):
    raw = b"".join(b"\x00" + b"\xff\xff\xff" * w for _ in range(h))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def test_annotate_png_writes_an_image_the_size_of_the_viewport(tmp_path: Path):
    src, dst = tmp_path / "raw.png", tmp_path / "annotated.png"
    _tiny_png(src)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        annotate_png(browser, src, dst, [Mark(2, 2, 10, 10, "here")], "Title", {"width": 320, "height": 200})
        browser.close()
    width, height = struct.unpack(">II", dst.read_bytes()[16:24])
    assert (width, height) == (320, 200)


class _FakeBrowser:
    version = "154.0.1"


def test_browser_label_names_google_chrome_on_the_normal_path():
    assert browser_label(_FakeBrowser(), None) == "Google Chrome 154.0.1"


def test_browser_label_names_chromium_when_the_runner_fell_back():
    assert browser_label(_FakeBrowser(), "Real Chrome failed to launch (x)") == "Chromium 154.0.1"
