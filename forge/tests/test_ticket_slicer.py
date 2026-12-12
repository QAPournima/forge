"""The slicer reads only an approved AI spec and keeps ticket scopes apart."""

import pytest

from ondemand.prd_doc import parse_prd, render_prd
from ondemand.ticket_slicer import slice_tickets


def _spec():
    body = render_prd(
        "QH-3", "Gift note", "U_ANA",
        title="Gift note",
        live=["The cart has no gift note.", "A shopper can add a one-line note."],
    )
    return parse_prd(body)["ai_spec"]


def test_three_layers_become_three_ordered_tickets():
    tickets = slice_tickets(_spec(), "APPROVED")
    assert [item["order_index"] for item in tickets] == [1, 2, 3]
    scopes = [tuple(item["target_paths"]) for item in tickets]
    assert len(scopes) == len(set(scopes))
    assert tickets[0]["acceptance_criteria_ids"] == ["AC-1"]
    assert tickets[1]["acceptance_criteria_ids"] == ["AC-2"]
    assert tickets[0]["verification_cmd"] == "pytest -q"
    assert tickets[0]["title"].startswith("[1/3]")


def test_a_draft_cannot_be_sliced():
    with pytest.raises(ValueError):
        slice_tickets(_spec(), "DRAFT")
