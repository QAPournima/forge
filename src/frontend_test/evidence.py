"""Evidence helpers for live validation runs.

- browser_label: name the browser for the report. Launch browsers with
  runner.launch_browser (Google Chrome first, bundled Chromium fallback).
- capture_finding: screenshot the page, then save an annotated copy with a
  numbered red box on each element the finding is about and a label saying
  what is wrong. Boxes come from the live element positions, never from
  hand-measured coordinates. The annotated copy is rendered by loading the
  original PNG in a browser with an SVG overlay, so the captured pixels are
  unchanged underneath.
"""

from __future__ import annotations

import base64
import html as html_lib
from dataclasses import dataclass
from pathlib import Path

from frontend_test.validation_report import Evidence

RED = "#e5322d"
LABEL_WIDTH = 460
_PAD = 6


def browser_label(browser, fallback_reason: str | None = None) -> str:
    """'Google Chrome 154.0...' or 'Chromium 140.0...' for the report's
    tested_on field. Pass the fallback_reason returned by
    runner.launch_browser -- the one shared Chrome-first launcher."""
    return f"{'Chromium' if fallback_reason else 'Google Chrome'} {browser.version}"


@dataclass
class Mark:
    x: float
    y: float
    w: float
    h: float
    label: str
    dashed: bool = False


def mark_for_box(box: dict, label: str, viewport: dict) -> Mark:
    """Turn a Playwright bounding box into a mark that fits inside the
    screenshot. An element outside the viewport is still marked, pinned to
    the nearest edge, dashed, and labelled as off-screen -- an off-screen
    control is often the finding itself."""
    vw, vh = viewport["width"], viewport["height"]
    x, y, w, h = box["x"], box["y"], box["width"], box["height"]
    x0, y0 = max(0, min(x, vw)), max(0, min(y, vh))
    x1, y1 = max(0, min(x + w, vw)), max(0, min(y + h, vh))
    fully_out = x >= vw or y >= vh or x + w <= 0 or y + h <= 0
    partly_out = not fully_out and (x < 0 or y < 0 or x + w > vw or y + h > vh)
    if fully_out:
        mw, mh = max(min(w, 40), 12), max(min(h, 40), 12)
        x0 = vw - mw if x >= vw else (0 if x + w <= 0 else x0)
        y0 = vh - mh if y >= vh else (0 if y + h <= 0 else y0)
        return Mark(x0, y0, mw, mh, f"{label} (off-screen)", dashed=True)
    if partly_out:
        return Mark(x0, y0, x1 - x0, y1 - y0, f"{label} (partly off-screen)", dashed=True)
    return Mark(x, y, w, h, label)


def _label_size(label: str) -> tuple[float, float]:
    """Approximate rendered size of a label tag (15px font, LABEL_WIDTH max)."""
    chars_per_line = (LABEL_WIDTH - 50) / 8
    lines = max(1, -(-(len(label) + 4) // int(chars_per_line)))
    width = min(LABEL_WIDTH, 50 + (len(label) + 4) * 8)
    return width, 16 + lines * 21


def _overlaps(a: tuple, b: tuple) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def label_position(mark: Mark, viewport: dict, avoid: list[tuple] | None = None) -> tuple[float, float]:
    """Place a mark's label below its box, else above, right, or left --
    the first spot that stays on screen and doesn't cover another box or an
    already-placed label (`avoid`: list of (x, y, w, h)). Falls back to below."""
    vw, vh = viewport["width"], viewport["height"]
    lw, lh = _label_size(mark.label)
    avoid = avoid or []
    clamp_x = lambda x: min(max(x, 8), vw - lw - 8)  # noqa: E731
    candidates = [
        (clamp_x(mark.x - _PAD), mark.y + mark.h + _PAD + 8),          # below
        (clamp_x(mark.x - _PAD), mark.y - _PAD - lh - 8),              # above
        (mark.x + mark.w + _PAD + 12, mark.y),                          # right
        (mark.x - _PAD - lw - 12, mark.y),                              # left
    ]
    for x, y in candidates:
        rect = (x, y, lw, lh)
        on_screen = x >= 0 and y >= 44 and x + lw <= vw and y + lh <= vh
        if on_screen and not any(_overlaps(rect, other) for other in avoid):
            return x, y
    return candidates[0][0], min(max(candidates[0][1], 44), vh - lh - 4)


def annotation_html(png_bytes: bytes, marks: list[Mark], title: str, viewport: dict) -> str:
    w, h = viewport["width"], viewport["height"]
    data = base64.b64encode(png_bytes).decode()
    holes, shapes, tags, placed = [], [], [], []
    for i, m in enumerate(marks, 1):
        rx, ry, rw, rh = m.x - _PAD, m.y - _PAD, m.w + 2 * _PAD, m.h + 2 * _PAD
        holes.append(f'<rect x="{rx}" y="{ry}" width="{rw}" height="{rh}" rx="8" fill="black"/>')
        dash = ' stroke-dasharray="10 6"' if m.dashed else ""
        shapes.append(f'<rect x="{rx}" y="{ry}" width="{rw}" height="{rh}" rx="8" fill="none" stroke="{RED}" stroke-width="4"{dash}/>')
        shapes.append(f'<circle cx="{rx}" cy="{ry}" r="15" fill="{RED}"/>'
                      f'<text x="{rx}" y="{ry + 5}" text-anchor="middle" font-size="16" font-weight="700" fill="#fff">{i}</text>')
        others = [(o.x - _PAD, o.y - _PAD, o.w + 2 * _PAD, o.h + 2 * _PAD) for o in marks if o is not m]
        lx, ly = label_position(m, viewport, avoid=others + placed)
        placed.append((lx, ly, *_label_size(m.label)))
        tags.append(f'<div class="tag" style="left:{lx}px;top:{ly}px"><b>{i}</b> {html_lib.escape(m.label)}</div>')
    return f"""<html><head><style>
body{{margin:0;width:{w}px;height:{h}px;position:relative;font-family:-apple-system,Helvetica,Arial,sans-serif}}
img,svg{{position:absolute;left:0;top:0;width:{w}px;height:{h}px}}
.tag{{position:absolute;max-width:{LABEL_WIDTH}px;background:{RED};color:#fff;font-size:15px;line-height:1.35;padding:7px 11px;border-radius:7px;box-shadow:0 3px 10px rgba(0,0,0,.35)}}
.tag b{{display:inline-block;background:#fff;color:{RED};border-radius:50%;width:20px;height:20px;text-align:center;line-height:20px;font-size:13px;margin-right:4px}}
.title{{position:absolute;left:0;right:0;top:0;background:rgba(20,20,20,.88);color:#fff;font-size:16px;font-weight:600;padding:9px 16px}}
</style></head><body>
<img src="data:image/png;base64,{data}">
<svg viewBox="0 0 {w} {h}"><defs><mask id="m"><rect width="{w}" height="{h}" fill="white"/>{''.join(holes)}</mask></defs>
<rect width="{w}" height="{h}" fill="rgba(0,0,0,.38)" mask="url(#m)"/>{''.join(shapes)}</svg>
{''.join(tags)}<div class="title">{html_lib.escape(title)}</div>
</body></html>"""


def annotate_png(browser, src, dst, marks: list[Mark], title: str, viewport: dict) -> None:
    page = browser.new_page(viewport=viewport)
    try:
        page.set_content(annotation_html(Path(src).read_bytes(), marks, title, viewport))
        page.wait_for_timeout(200)
        page.screenshot(path=str(dst))
    finally:
        page.close()


def capture_finding(page, stem, targets, title: str) -> Evidence:
    """Screenshot `page` as <stem>.raw.png and write <stem>.png with each
    target marked. `targets` is [(locator, label)] or [(locator, label, dashed)].
    Returns the Evidence for the annotated image."""
    stem = Path(stem)
    stem.parent.mkdir(parents=True, exist_ok=True)
    raw, out = stem.with_suffix(".raw.png"), stem.with_suffix(".png")
    viewport = page.viewport_size
    marks = []
    for target in targets:
        locator, label = target[0], target[1]
        box = locator.bounding_box()
        if box is None:
            raise ValueError(f"cannot mark {label!r}: element not rendered")
        mark = mark_for_box(box, label, viewport)
        if len(target) > 2 and target[2]:
            mark.dashed = True
        marks.append(mark)
    page.screenshot(path=str(raw))
    annotate_png(page.context.browser, raw, out, marks, title, viewport)
    return Evidence(path=str(out), caption=title, kind="image")
