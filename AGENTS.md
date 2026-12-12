# AGENTS.md — Engineering Rules for FORGE

## Repository Overview
FORGE (`QAPournima/forge`) turns a requirement into a Confluence PRD, ordered tickets, sequential MRs, QA runs, developer tasks, and final PRD sign-off.
- `forge/src/ondemand/`: Core orchestrator, CLI (`ondemand.cli serve`), Slack/Teams handlers, SQLite state (`state/`), and tracker/git/Confluence providers (`providers.py`).
- `src/` & `tests/`: Canary Playwright checks (`tests/*_live.py`) and ticket planner (`CANARY_DIR`).
- `cdo-agent/`: The developer task. It investigates QA failures, drafts fixes, and opens fix MRs.
- `native-mobile-flow/`: Appium mobile test runner and safety checks.
- `templates/`: Markdown/HTML templates (including `prd_confluence.md`).

## Core Architecture & Safety Rules
1. **Preserve Zero-Account Demo Mode:**
   - When `JIRA_API_TOKEN=dummy-jira-token` or `GITHUB_TOKEN=dummy-github-token`, NEVER make external network calls to Atlassian, GitHub, or GitLab.
   - All new providers (including Confluence) MUST support a local file-backed fallback under `state/` when dummy tokens are active.
2. **Multi-Tool Provider Pattern:**
   - Register new external integrations in `forge/src/ondemand/providers.py` matching existing adapter shapes (`_TICKETS`, `_CHANGES`, `_DOCS`). Do not hardcode Jira-only or GitHub-only URLs in Slack messages.
3. **Dual-Zone PRD Contract:**
   - Confluence PRDs always contain two delimited blocks:
     - `<!-- HUMAN_PRD_START -->` ... `<!-- HUMAN_PRD_END -->`
     - `<!-- AI_SPEC_START -->` ... `<!-- AI_SPEC_END -->` (valid YAML)
   - Downstream ticket slicing and QA cross-verification must parse ONLY the approved `AI_SPEC` block fetched at approval time.
4. **Sequential Ticket & Branch Isolation:**
   - Tickets execute strictly in `order_index` sequence (`1..N`).
   - Branch naming: `forge/<QH-id>/<ticket-key>`, stacked sequentially so ticket `N` builds on ticket `N-1`.

## Autonomous Execution & Testing Guardrails
- **Run tests before finishing any ticket:**
  ```bash
  cd forge && .venv/bin/pytest -q
  ```
- **No test cheating:** Never delete failing tests, weaken assertions, or bypass verification commands to force a green exit code.
- **Retry ceiling:** Stop after **5 failed fix attempts** on a single ticket, log the exact traceback and blocker into the run state, and surface it cleanly rather than looping infinitely.
- **Keep `state/` and `.env` untracked:** Never commit SQLite databases, local run artifacts, or real API tokens.
