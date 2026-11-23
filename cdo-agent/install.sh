#!/bin/bash
# Set up messaging-cdo-agent for the person running it.
#   ./install.sh              first time: creates config files to edit; after that: checks your setup (schedule stays off)
#   ./install.sh --enable     checks your setup, then installs and starts the schedule
#   ./install.sh --enable-dry-run  same, but scheduled runs use --dry-run (nothing goes to Jira)
#   ./install.sh --uninstall  removes the schedule
set -euo pipefail
cd "$(dirname "$0")"

if [[ "${1:-}" == "--uninstall" ]]; then
  .venv/bin/python -m cdo_agent.install_launchd --uninstall
  exit 0
fi

[[ -d .venv ]] || python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt

created=0
if [[ ! -f config/profile.yaml ]]; then
  cp config/profile.example.yaml config/profile.yaml
  echo "Created config/profile.yaml: set your email, name and repos_root."
  created=1
fi
if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "Created .env: add your Atlassian API token and the shared Slack bot token."
  created=1
fi
if [[ $created == 1 ]]; then
  echo "Then run ./install.sh again."
  exit 0
fi

.venv/bin/python -m cdo_agent.doctor
if [[ "${1:-}" == "--enable" ]]; then
  .venv/bin/python -m cdo_agent.install_launchd --install
  exit 0
fi
if [[ "${1:-}" == "--enable-dry-run" ]]; then
  .venv/bin/python -m cdo_agent.install_launchd --install --dry-run
  exit 0
fi
echo
echo "Setup OK. The schedule is NOT on yet. Try it in dry-run first (DMs start with [DRY RUN], nothing goes to Jira):"
echo "  .venv/bin/python -m cdo_agent.runner --dry-run                  # 1. baseline: starts from now"
echo "  .venv/bin/python -m cdo_agent.runner --dry-run --add MES-1234   # 2. queue an existing ticket"
echo "  .venv/bin/python -m cdo_agent.runner --dry-run                  # 3. run this a few times, reply in the DM"
echo "Then turn on the schedule: ./install.sh --enable"
