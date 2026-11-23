"""Find new Support/CDO tickets in Jira that belong to this person."""

from __future__ import annotations

from datetime import datetime, timedelta

from cdo_agent.config import Config
from cdo_agent.jira import assignee_id

_OVERLAP = timedelta(minutes=5)  # tickets are de-duplicated by key, so a small overlap is safe


def _jql_time(dt: datetime) -> str:
    return dt.astimezone().strftime("%Y/%m/%d %H:%M")


def _queries(cfg: Config, since: datetime, cdo_on: bool, my_account_id: str = "") -> list[tuple[str, str]]:
    """(issue type, JQL). Support (always): assigned to me and updated since the window, so a ticket assigned to me
    after it was created is found too (already tracked keys are skipped by _add). CDO (only when cdo_on): created since."""
    done = ", ".join(f'"{s}"' for s in cfg.done_statuses)
    when = _jql_time(since - _OVERLAP)
    head = f'project = "{cfg.jira_project}" AND'
    tail = f"AND status NOT IN ({done})"
    queries = [(cfg.support_issue_type, f'{head} assignee = "{my_account_id}" AND updated >= "{when}" {tail} '
                                        f'AND issuetype = "{cfg.support_issue_type}"')]
    if cdo_on:
        queries.append((cfg.cdo_issue_type, f'{head} created >= "{when}" {tail} AND issuetype = "{cfg.cdo_issue_type}"'))
    return queries


def jira_queries(cfg: Config, since: datetime, cdo_on: bool, my_account_id: str = "") -> list[str]:
    return [jql for _, jql in _queries(cfg, since, cdo_on, my_account_id)]


def eligible(issue: dict, my_account_id: str, support: bool = False) -> bool:
    """Support tickets: only when assigned to me. Other (CDO) tickets: unassigned or mine."""
    owner = assignee_id(issue)
    return owner == my_account_id if support else owner is None or owner == my_account_id


def collect_jira_typed(jira, cfg: Config, since: datetime, cdo_on: bool, my_account_id: str) -> dict[str, str]:
    """{key: issue type} of the new tickets that are mine to pick up."""
    found: dict[str, str] = {}
    for issue_type, jql in _queries(cfg, since, cdo_on, my_account_id):
        for issue in jira.search(jql):
            if eligible(issue, my_account_id, support=issue_type == cfg.support_issue_type):
                found[issue["key"]] = issue_type
    return found


def collect_jira(jira, cfg: Config, since: datetime, cdo_on: bool, my_account_id: str) -> list[str]:
    return sorted(collect_jira_typed(jira, cfg, since, cdo_on, my_account_id))
