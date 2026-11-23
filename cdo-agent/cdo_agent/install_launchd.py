"""Generate and load the launchd job for whoever runs it (path, claude location and hours from their machine)."""

from __future__ import annotations

import argparse
import getpass
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

from cdo_agent.config import ConfigError, load_config

ROOT = Path(__file__).resolve().parents[1]
LOG = Path.home() / "Library" / "Logs" / "messaging-cdo-agent.log"


def job_label() -> str:
    return f"com.{getpass.getuser()}.messaging-cdo-agent"


def calendar_intervals(weekdays, start_hour: int, end_hour: int, every_minutes: int) -> list[dict]:
    if every_minutes <= 0:
        raise ValueError(f"every_minutes must be positive, got {every_minutes}")
    out = []
    for wd in weekdays:
        minute = start_hour * 60
        while minute <= end_hour * 60:
            out.append({"Weekday": wd, "Hour": minute // 60, "Minute": minute % 60})
            minute += every_minutes
    return out


def build_plist(*, label, python, root, claude_dir, log_path, intervals, dry_run=False) -> bytes:
    return plistlib.dumps({
        "Label": label,
        "ProgramArguments": [str(python), "-m", "cdo_agent.runner", *(["--dry-run"] if dry_run else [])],
        "WorkingDirectory": str(root),
        "EnvironmentVariables": {"PATH": f"{claude_dir}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
        "StartCalendarInterval": intervals,
        "StandardOutPath": str(log_path),
        "StandardErrorPath": str(log_path),
        "RunAtLoad": False,
    })


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--install", action="store_true")
    group.add_argument("--uninstall", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="scheduled runs use --dry-run: nothing goes to Jira")
    args = parser.parse_args(argv)
    label = job_label()
    plist_path = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", domain, str(plist_path)], capture_output=True)
    if args.uninstall:
        plist_path.unlink(missing_ok=True)
        print(f"Removed {plist_path}")
        return 0
    claude = shutil.which("claude")
    if not claude:
        print("Cannot find the claude CLI on PATH.", file=sys.stderr)
        return 1
    try:
        cfg = load_config(ROOT)
    except ConfigError as e:
        print(f"Config error: {e}", file=sys.stderr)
        return 2
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    plist_path.write_bytes(build_plist(
        label=label, python=ROOT / ".venv" / "bin" / "python", root=ROOT, claude_dir=Path(claude).parent,
        log_path=LOG, intervals=calendar_intervals(cfg.weekdays, cfg.start_hour, cfg.end_hour, cfg.every_minutes),
        dry_run=args.dry_run))
    subprocess.run(["launchctl", "bootstrap", domain, str(plist_path)], check=True)
    mode = "DRY RUN (nothing goes to Jira)" if args.dry_run else "LIVE (approve posts to Jira)"
    print(f"Installed {label} in {mode}: every {cfg.every_minutes} min, {cfg.start_hour}:00-{cfg.end_hour}:00, "
          f"weekdays {list(cfg.weekdays)}. Log: {LOG}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
