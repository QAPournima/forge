from datetime import datetime, timezone

from cdo_agent.intake import collect_jira, eligible, jira_queries

SINCE = datetime(2026, 10, 6, 8, 0, tzinfo=timezone.utc)


def test_queries_support_always_cdo_only_when_cdo_is_on(cfg):
    off = jira_queries(cfg, SINCE, cdo_on=False)
    on = jira_queries(cfg, SINCE, cdo_on=True)
    assert len(off) == 1 and 'issuetype = "Support Ticket"' in off[0]
    assert len(on) == 2 and 'issuetype = "CDO"' in on[1]
    assert 'project = "MES"' in on[0] and "updated >=" in on[0]
    assert 'status NOT IN ("Done", "Closed", "Won\'t Do")' in on[0]


def test_eligible_cdo_unassigned_or_mine_support_only_mine():
    assert eligible({"fields": {"assignee": None}}, "me")
    assert eligible({"fields": {"assignee": {"accountId": "me"}}}, "me")
    assert not eligible({"fields": {"assignee": {"accountId": "ajay"}}}, "me")
    assert not eligible({"fields": {"assignee": None}}, "me", support=True)
    assert eligible({"fields": {"assignee": {"accountId": "me"}}}, "me", support=True)


class FakeJira:
    def __init__(self, results):
        self.results = results
        self.queries = []

    def search(self, jql):
        self.queries.append(jql)
        return self.results.pop(0)


def test_collect_dedups_and_drops_other_peoples_tickets(cfg):
    jira = FakeJira([
        [{"key": "MES-2", "fields": {"assignee": {"accountId": "me"}}}, {"key": "MES-3", "fields": {"assignee": {"accountId": "ajay"}}}],
        [{"key": "MES-1", "fields": {"assignee": {"accountId": "me"}}}, {"key": "MES-2", "fields": {"assignee": None}}],
    ])
    assert collect_jira(jira, cfg, SINCE, True, "me") == ["MES-1", "MES-2"]


def test_support_query_is_assigned_to_me_and_catches_later_assignment(cfg):
    sup, cdo = jira_queries(cfg, SINCE, True, "acc-1")
    assert 'assignee = "acc-1"' in sup and "updated >=" in sup and "created >=" not in sup
    assert 'issuetype = "Support Ticket"' in sup and "status NOT IN" in sup
    assert "created >=" in cdo and "assignee" not in cdo


def test_a_ticket_assigned_to_me_after_creation_is_tracked_once(cfg):
    from cdo_agent.runner import _add  # noqa: F401
    jira = FakeJira([[{"key": "MES-9", "fields": {"assignee": {"accountId": "me"}}}]])
    assert collect_jira(jira, cfg, SINCE, False, "me") == ["MES-9"]
    assert 'assignee = "me"' in jira.queries[0]
