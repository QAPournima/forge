# Backend_Test

Local, dev-invoked tool for verifying backend/API-level messaging fixes against
real staging, using real data. The backend-side sibling to `Frontend_Test`
(which only covers browser/UI-visible regressions) -- see
`docs/superpowers/specs/2026-09-25-Backend_Test-design.md` for the full design.

## Setup

1. `pip install -r requirements.txt`
2. `cp .env.example .env` and fill in real values:
   - `STAGING_PUBLIC_API_ID` / `STAGING_PUBLIC_API_TOKEN` -- a staging-only Public API key.
   - `STAGING_LEGOS_COMPANY_ID` / `STAGING_LEGOS_LINE_ID` / `STAGING_TEST_DESTINATION_NUMBER` --
     a staging company/line already routed through Legos, safe for automated test sends.
     Never a real customer's company/line.
   - `WEBHOOK_RECEIVER_UUID` -- create a persistent endpoint at https://webhook.site,
     then register its URL (`https://webhook.site/<uuid>`) as the staging test company's
     Public API webhook callback URL via the QualityHub Overview's integration settings.
     This is a one-time manual step, not automated by this project.
   - For GraphQL/Storefront checks only: `AGENT_289335_EMAIL` / `AGENT_289335_PASSWORD`
     (a real staging agent's login) and `TEMPLATE_ID` (an existing approved template,
     used to look up the agent's company's real WABA ID). Also run
     `playwright install chromium` once -- `lib/storefront_login.py` needs the browser
     binary for its one-time login step (see below).

## Running a check

One-off, ticket-driven checks -- run directly:

```bash
python checks/mes_5291_legos_webhook_id.py
```

General multi-carrier Public API coverage -- run as a module with the carrier name
(`twilio` or `bandwidth`; Legos has no confirmed staging target, see `.env.example`):

```bash
python -m checks.public_api_send_roundtrip twilio
python -m checks.public_api_send_roundtrip bandwidth
```

Sends via both Public API paths (the proxy `/messages/send` and native
`/messages/native/send` endpoints) and confirms a webhook arrives for each.

GraphQL/Storefront round-trip check -- the one check that uses a real (headless)
browser, for the one-time login step only (see Safety below):

```bash
python -m checks.whatsapp_template_create_roundtrip MES0000_test_template
```

Logs in as a real staging agent, creates a valid WhatsApp template via the
`createTemplate` GraphQL mutation, and confirms the full chain (login → GraphQL →
internal-api → messaging service → Twilio) works end-to-end. This does **not**
verify any specific ticket's bug fix -- it's general chain-health coverage, same
role `public_api_send_roundtrip.py` plays for SMS. Name the template after your
own ticket/run context (its first argument) -- never "canary" as a name, it's a
real, visible template on a real staging company's WhatsApp account.

All checks print a `PASS`/`FAIL` summary formatted to paste directly into an MR
description or Jira comment. Exit non-zero on failure.

## Running the unit tests

```bash
pytest
```

## Safety

Every check targets a staging-only company/line, provided via `.env`, never derived
from the ticket being verified. `lib/public_api_client.py` hard-fails before sending
if the configured company ID matches a known real (production) account -- see
`DENYLISTED_COMPANY_IDS` in that file.

This project is API-only by design -- no browser automation -- with one deliberate,
contained exception: `lib/storefront_login.py` uses Playwright for a single login
step, because QualityHub Storefront's staging login has no scriptable non-browser path.
Everything after that one login is plain HTTP.
