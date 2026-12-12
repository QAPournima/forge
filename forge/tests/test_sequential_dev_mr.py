"""Tickets run in order. A ticket that never passes stops the queue."""

from ondemand.sequential_dev import run_sequence


def _tickets():
    return [
        {"ticket_key": "QH-3-1", "order_index": 1, "acceptance_criteria_ids": ["AC-1"]},
        {"ticket_key": "QH-3-2", "order_index": 2, "acceptance_criteria_ids": ["AC-2"]},
        {"ticket_key": "QH-3-3", "order_index": 3, "acceptance_criteria_ids": ["AC-2"]},
    ]


def test_three_tickets_open_three_stacked_mrs():
    result = run_sequence("QH-3", _tickets(), base_branch="main", prd_url="file:///prd")
    assert result["ok"] is True
    assert [item["order_index"] for item in result["tickets"]] == [1, 2, 3]
    assert result["tickets"][0]["branch"] == "forge/QH-3/QH-3-1"
    assert result["tickets"][0]["parent"] == "main"
    assert result["tickets"][1]["parent"] == "forge/QH-3/QH-3-1"
    assert result["tickets"][2]["parent"] == "forge/QH-3/QH-3-2"
    assert all(item["mr_url"] for item in result["tickets"])


def test_ticket_two_stops_the_queue_after_five_tries():
    calls = []

    def verify(ticket):
        calls.append(ticket["order_index"])
        return ticket["order_index"] != 2

    result = run_sequence("QH-3", _tickets(), verify=verify)
    assert result["ok"] is False
    assert result["stopped_before"] == 3
    assert [item["order_index"] for item in result["tickets"]] == [1]
    assert calls.count(2) == 5
    assert 3 not in calls
    assert "verification_cmd failed" in result["blocker"]["error"]
