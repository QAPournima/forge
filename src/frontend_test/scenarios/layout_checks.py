"""Generic layout-correctness assertions -- pure geometry checks, no
message sent, no UI interaction beyond navigation. Answers task #3's own
open design question ("needs a design decision on how to assert this
programmatically") with two structural checks that generalize across any
element, rather than hardcoding pixel widths for one specific screen:

1. assert_no_self_overflow: does an element's own CONTENT overflow its own
   box (scrollWidth/scrollHeight > clientWidth/clientHeight)? This is the
   right check for "is this container clipping/breaking its layout" --
   independent of viewport size, zoom, or font rendering differences
   across machines, unlike a hardcoded pixel comparison.
2. assert_contained_within: is a child element's rendered bounding box
   fully inside its ancestor's bounding box? This is the right check for
   "does this bubble's text/media visually escape the bubble" -- a case
   assert_no_self_overflow alone would miss if the child renders SMALLER
   than its own content box would suggest but still pokes outside the
   parent (e.g. negative margin, absolute positioning).

A small pixel tolerance is used throughout since sub-pixel rendering
differences are real and not the kind of "overflow" this is meant to catch.
"""

from playwright.sync_api import Locator

_TOLERANCE_PX = 2


def element_overflows_self(locator: Locator) -> bool:
    return locator.evaluate(
        "el => el.scrollWidth > el.clientWidth + 2 || el.scrollHeight > el.clientHeight + 2"
    )


def assert_no_self_overflow(locator: Locator, description: str) -> None:
    assert not element_overflows_self(locator), (
        f"{description}: content overflows its own container "
        f"(scrollWidth/scrollHeight exceeds clientWidth/clientHeight)"
    )


def is_contained_within(child: Locator, parent: Locator) -> bool:
    child_box = child.bounding_box()
    parent_box = parent.bounding_box()
    if child_box is None or parent_box is None:
        # Not renderable/visible -- not this check's job to catch that.
        return True
    return (
        child_box["x"] >= parent_box["x"] - _TOLERANCE_PX
        and child_box["y"] >= parent_box["y"] - _TOLERANCE_PX
        and child_box["x"] + child_box["width"] <= parent_box["x"] + parent_box["width"] + _TOLERANCE_PX
        and child_box["y"] + child_box["height"] <= parent_box["y"] + parent_box["height"] + _TOLERANCE_PX
    )


def assert_contained_within(child: Locator, parent: Locator, description: str) -> None:
    assert is_contained_within(child, parent), (
        f"{description}: element's bounding box extends outside its expected parent's bounds"
    )
