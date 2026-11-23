"""Check a person's setup before installing the schedule: config, Jira, Slack, CDO group, claude CLI, repos."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from cdo_agent.config import ConfigError, load_config
from cdo_agent.control import switches_text
from cdo_agent.jira import JiraClient
from cdo_agent.slack import SlackClient, SlackError
from cdo_agent.slack_intake import UNREADABLE

ROOT = Path(__file__).resolve().parents[1]


def canary_tools(root: Path) -> str:
    """The canary parts Phase 3 uses: the report tool with its approval guard, and the backend checks package."""
    tool = Path(root) / "scripts" / "post_validation.py"
    if not tool.is_file():
        raise RuntimeError(f"missing {tool}")
    package = Path(root) / "src" / "frontend_test" / "post_validation.py"  # the script may be a thin entry point
    script = tool.read_text(errors="replace")
    delegates = "frontend_test.post_validation" in script and package.is_file()
    if "APPROVED-POST" not in script and not (delegates and "APPROVED-POST" in package.read_text(errors="replace")):
        raise RuntimeError(f"{tool} has no APPROVED-POST guard; update the canary")
    checks = Path(root) / "Backend_Test" / "checks"
    if not checks.is_dir():
        raise RuntimeError(f"missing {checks}")
    return "post_validation.py with its approval guard, backend checks"


def tasks_ready(review_channel_id: str | None, canary_root: Path) -> str:
    """Ad-hoc tasks need the review channel (they start from `task:` there) and the canary's check template."""
    if not review_channel_id:
        return "off: set person.review_channel_id in config/profile.yaml to hand the agent `task:` asks"
    template = Path(canary_root) / "templates" / "verify_fix_live_template.py"
    if not template.is_file():
        raise RuntimeError(f"missing {template} (one-off checks are based on it)")
    return "on: post `task: <ask or Slack link>` in your review channel"


def switches_line(state_dir: Path) -> str:
    """Support and CDO switches as the last run left them (state/_meta.json); running when there is no state yet."""
    path = Path(state_dir) / "_meta.json"
    meta = json.loads(path.read_text()) if path.is_file() else {}
    return switches_text(meta)


def channel_read_status(slack, name: str, cid: str) -> tuple[str, str]:
    """("OK" | "INFO", text): can the bot read this team channel with its own token? Never a failure:
    a channel it is not in is still read through the claude.ai connector."""
    try:
        slack.channel_name(cid)
        slack.history(cid, "0", limit=1)
        return "OK", f"bot reads #{name} directly"
    except SlackError as e:
        why = str(e)
    except Exception as e:  # noqa: BLE001 -- a check only
        why = f"could not check ({e})"
    if any(code in why for code in UNREADABLE):
        return "INFO", f"#{name}: bot not in channel, using the claude.ai connector (invite the bot to read it for free)"
    return "INFO", f"#{name}: {why}; using the claude.ai connector"


def main() -> int:
    try:
        cfg = load_config(ROOT)
    except ConfigError as e:
        print(f"FAIL config: {e}")
        return 1
    ok = True

    def check(name, fn):
        nonlocal ok
        try:
            print(f"OK   {name}: {fn()}")
        except Exception as e:
            ok = False
            print(f"FAIL {name}: {e}")

    jira = JiraClient(cfg.jira_base_url, cfg.atlassian_email, cfg.atlassian_api_token)
    slack = SlackClient(cfg.slack_bot_token)
    check("Jira login", lambda: jira.myself()["displayName"])
    check("Slack user", lambda: slack.lookup_user_id(cfg.email))
    check("CDO group", lambda: "member now" if slack.lookup_user_id(cfg.email)
          in slack.usergroup_members(cfg.cdo_usergroup_id) else "not a member now (CDO tickets paused until you are)")
    check("switches (stop/resume commands)", lambda: switches_line(cfg.state_dir))
    check("claude CLI", lambda: subprocess.run(["claude", "--version"], capture_output=True, text=True,
                                               check=True).stdout.strip())
    def glab_login():
        if subprocess.run(["glab", "auth", "status"], capture_output=True).returncode != 0:
            raise RuntimeError("run: glab auth login")
        return "ok"

    def canary_ready():
        root = cfg.validation.canary_root
        if not (root / ".venv" / "bin" / "python").is_file():
            raise RuntimeError(f"no .venv in {root}")
        return str(root)

    check("glab login", glab_login)
    check("canary for validation", canary_ready)
    check("canary tools", lambda: canary_tools(cfg.validation.canary_root))
    check("ad-hoc tasks", lambda: tasks_ready(cfg.review_channel_id, cfg.validation.canary_root))
    for name, cid in cfg.slack_channels:
        level, text = channel_read_status(slack, name, cid)
        print(f"{level:<4} channel read: {text}")
    found = [r for r in cfg.repos if cfg.repo_path(r).is_dir()]
    print(f"INFO repos under {cfg.repos_root}: {', '.join(found) or 'none (investigation reads no code)'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
