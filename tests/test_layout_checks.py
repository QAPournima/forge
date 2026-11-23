"""Unit tests for the pure-geometry part of layout_checks -- is_contained_within's
math only, using fake Locator-like objects with a bounding_box() method
instead of a real Playwright page. element_overflows_self is not
unit-tested here since it's a real browser evaluate() call with nothing
pure to test in isolation."""

from frontend_test.scenarios.layout_checks import is_contained_within


class _FakeLocator:
    def __init__(self, box):
        self._box = box

    def bounding_box(self):
        return self._box


def test_child_fully_inside_parent_is_contained():
    parent = _FakeLocator({"x": 0, "y": 0, "width": 100, "height": 100})
    child = _FakeLocator({"x": 10, "y": 10, "width": 50, "height": 50})
    assert is_contained_within(child, parent) is True


def test_child_extending_past_parent_right_edge_is_not_contained():
    parent = _FakeLocator({"x": 0, "y": 0, "width": 100, "height": 100})
    child = _FakeLocator({"x": 80, "y": 10, "width": 50, "height": 20})
    assert is_contained_within(child, parent) is False


def test_child_extending_above_parent_top_edge_is_not_contained():
    parent = _FakeLocator({"x": 0, "y": 0, "width": 100, "height": 100})
    child = _FakeLocator({"x": 10, "y": -5, "width": 20, "height": 20})
    assert is_contained_within(child, parent) is False


def test_child_exactly_matching_parent_bounds_is_contained():
    parent = _FakeLocator({"x": 0, "y": 0, "width": 100, "height": 100})
    child = _FakeLocator({"x": 0, "y": 0, "width": 100, "height": 100})
    assert is_contained_within(child, parent) is True


def test_small_subpixel_overflow_within_tolerance_is_contained():
    parent = _FakeLocator({"x": 0, "y": 0, "width": 100, "height": 100})
    child = _FakeLocator({"x": 0, "y": 0, "width": 101, "height": 100})
    assert is_contained_within(child, parent) is True


def test_none_bounding_box_is_treated_as_contained():
    # Not visible/renderable -- not this check's job to flag that.
    parent = _FakeLocator({"x": 0, "y": 0, "width": 100, "height": 100})
    child = _FakeLocator(None)
    assert is_contained_within(child, parent) is True
