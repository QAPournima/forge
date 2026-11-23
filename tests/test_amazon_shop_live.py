"""Shop flow on the public store: look, search, cart, and leave before paying."""

import json
import os
import subprocess
import time
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from frontend_test.phone_browser import connect_phone
from frontend_test.runner import launch_browser
from frontend_test.scenarios.amazon_shop import (
    add_current_product_to_cart,
    explore_home,
    open_first_result,
    open_store,
    proceed_toward_payment_then_leave,
    remove_from_cart,
    search_product,
)


def _remember(nodeid: str, video: str | None, screenshot: str | None, trace: str | None,
              duration_ms: int | None, passed: bool, error: str | None) -> None:
    run_dir = os.environ.get("QH_RUN_DIR")
    if not run_dir:
        return
    path = Path(run_dir) / "evidence.json"
    items = json.loads(path.read_text()) if path.exists() else []
    items.append({"nodeid": nodeid, "video": video, "screenshot": screenshot, "trace": trace,
                  "duration_ms": duration_ms, "passed": passed, "error": error})
    path.write_text(json.dumps(items))


def _finish(request, run_dir, folder, shot, trace, video_path, started, tab_error=None):
    if not folder:
        return
    root = Path(run_dir)

    def rel(path):
        return str(Path(path).relative_to(root)) if path and Path(path).is_file() else None

    report = getattr(request.node, "rep_call", None)
    failed = bool(report and report.failed)
    error = tab_error
    if failed and getattr(report, "longreprtext", None):
        error = "\n".join(report.longreprtext.strip().splitlines()[-8:])
    _remember(request.node.nodeid, rel(video_path), rel(shot), rel(trace),
              round((time.monotonic() - started) * 1000), not failed, error)


@pytest.fixture
def page(request):
    run_dir = os.environ.get("QH_RUN_DIR")
    folder = Path(run_dir) / "evidence" / request.node.name if run_dir else None
    if folder:
        folder.mkdir(parents=True, exist_ok=True)
    if os.environ.get("QH_MOBILE"):
        yield from _phone_page(request, run_dir, folder)
        return
    with sync_playwright() as playwright:
        browser, fallback = launch_browser(playwright)
        if fallback:
            print(f"[browser-fallback] {fallback}")
        context = browser.new_context(record_video_dir=str(folder) if folder else None)
        if folder:
            context.tracing.start(screenshots=True, snapshots=True)
        tab = context.new_page()
        tab.set_default_timeout(45000)
        shot = folder / "screenshot.png" if folder else None
        trace = folder / "trace.zip" if folder else None
        started = time.monotonic()
        try:
            yield tab
        finally:
            if shot:
                try:
                    tab.screenshot(path=str(shot))
                except Exception:
                    shot = None
            if trace:
                try:
                    context.tracing.stop(path=str(trace))
                except Exception:
                    trace = None
            video = tab.video
            context.close()
            browser.close()
            if folder:
                video_path = None
                if video:
                    try:
                        video_path = video.path()
                    except Exception:
                        video_path = None
                _finish(request, run_dir, folder, shot, trace, video_path, started)


def _phone_page(request, run_dir, folder):
    """One shop check in the phone's Chrome. A screen recording is the video."""
    tab = connect_phone()
    tab.set_default_timeout(45000)
    shot = folder / "screenshot.png" if folder else None
    started = time.monotonic()
    recording = None
    if folder:
        recording = subprocess.Popen(
            ["adb", "shell", "screenrecord", "--time-limit", "90", "/sdcard/qh-shop.mp4"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        time.sleep(0.4)
    try:
        yield tab
    finally:
        if shot:
            try:
                tab.screenshot(path=str(shot))
            except Exception:
                shot = None
        tab.close()
        video_path = None
        if recording:
            subprocess.run(["adb", "shell", "pkill", "-l", "2", "screenrecord"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                recording.wait(timeout=5)
            except subprocess.TimeoutExpired:
                recording.kill()
            time.sleep(0.5)
            target = folder / "video.mp4"
            pulled = subprocess.run(["adb", "pull", "/sdcard/qh-shop.mp4", str(target)],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if pulled.returncode == 0 and target.is_file() and target.stat().st_size > 0:
                video_path = target
        _finish(request, run_dir, folder, shot, None, video_path, started)


def test_open_the_store_and_explore_the_home_page(page):
    open_store(page)
    explore_home(page)


def test_search_for_headphones(page):
    open_store(page)
    search_product(page, "headphones")


def test_add_the_first_headphone_to_the_cart(page):
    open_store(page)
    search_product(page, "headphones")
    open_first_result(page)
    add_current_product_to_cart(page)


def test_remove_the_headphone_from_the_cart(page):
    open_store(page)
    search_product(page, "headphones")
    open_first_result(page)
    add_current_product_to_cart(page)
    remove_from_cart(page)


def test_reach_checkout_and_leave_before_payment(page):
    open_store(page)
    search_product(page, "headphones")
    open_first_result(page)
    add_current_product_to_cart(page)
    proceed_toward_payment_then_leave(page)


def test_the_cart_badge_shows_ninety_nine_items(page):
    """A real store check that fails: the cart badge is not 99."""
    open_store(page)
    badge = page.locator("#nav-cart-count")
    shown = badge.inner_text(timeout=10000).strip() if badge.count() else "no badge"
    assert shown == "99", f"Cart badge showed {shown!r}."


@pytest.mark.skip(reason="No store account is configured, so a placed order cannot be opened or cancelled.")
def test_cancel_a_placed_order():
    """A signed-in order is not part of this visit."""
