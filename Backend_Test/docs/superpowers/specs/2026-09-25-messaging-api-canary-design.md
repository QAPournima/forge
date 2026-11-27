# Backend_Test — design

**Status**: Approved design, not yet implemented.
**Date**: 2026-09-25
**Owner**: Pournima Tele

## Why

`Frontend_Test` covers browser/UI-visible messaging regressions in QualityHub Storefront. It has no way to test backend/API-level correctness — behavior that's only observable in a Public API webhook payload, a carrier callback, or similar HTTP-only surface never rendered in the Storefront UI.

MES-5291 is the concrete case that surfaced this gap: a Legos-routed message's outbound `message.status_updated` webhook carries a synthetic message ID instead of the real one, in `data.id`. Nothing about this is visible in the Storefront UI — the fix needs a check that talks to the Public API and inspects the actual webhook payload, not a browser.

This project is the backend-side sibling Frontend_Test doesn't cover: a local, dev-invoked tool for verifying backend/API-level messaging fixes against real staging, using real data, following the same "run before merge, run again after merge" discipline Frontend_Test's `qa-validation-in-dev` skill already established.

## Non-goals (v1)

- No GitLab repo. This is a local-only project on the dev's machine for now — same path Frontend_Test itself took (prove the pattern locally first, promote to a shared repo later if it earns its keep).
- No recurring CI canary, no schedule, no overview, no Slack channel. Dev-invoked only, two stages (local, post-merge) — see "Workflow" below.
- No browser automation of any kind. This project is HTTP/API-only: Public API calls in, captured webhook payloads out.
- No permanent regression suite. Each ticket gets its own one-off check under `checks/`, not a shared library of "the SMS suite," "the WhatsApp suite," etc. (Revisit if/when this project accumulates enough checks that a shared permanent suite would earn its keep — not assumed here.)

## Safety: real data, staging only, never the ticket's own account

MES-5291 itself is about a **production** company (488261) and line (810742). This project must never send a message through that company/line, or any other real customer account — see the standing rule that production accounts used for investigation are read-only, never written to.

Every check in this project targets a **staging** company/line explicitly designated for QA use, provided via `.env` (`STAGING_LEGOS_COMPANY_ID`, `STAGING_LEGOS_LINE_ID`, etc.) — never a value read out of the ticket being verified. `lib/public_api_client.py` hard-fails before sending if the configured company ID appears on a small hardcoded denylist seeded with `488261` (and any other real company ID this project's checks happen to reference in the future) — a concrete code guard, not just a comment or a convention someone has to remember.

## Repo layout

```
Backend_Test/
  checks/
    mes_5291_legos_webhook_id.py   # one file per ticket-driven check
  lib/
    public_api_client.py           # send_message() -> real message_id
    webhook_receiver.py             # get_webhook_payload(message_id) -> dict
  .claude/skills/
    backend-validation-in-dev/
      SKILL.md
  .env.example
  README.md
```

`checks/` holds one file per ticket, following `ticket-regression-suite`'s per-ticket pattern rather than frontend-canary's permanent-suite pattern — appropriate here since v1 is one-off verification checks, not a recurring suite (see Non-goals).

## MES-5291 check

`checks/mes_5291_legos_webhook_id.py`:

1. `public_api_client.send_message(company_id, line_id, to_number, body)` — POSTs to the staging Public API, returns the real `message_id` (the API's own returned ID for the send).
2. `webhook_receiver.get_webhook_payload(message_id, timeout_s=60)` — polls a pre-registered webhook.site endpoint for the captured HTTP POST tied to that `message_id`, returning the parsed JSON payload once found (or raising `TimeoutError` on timeout).
3. Assert the payload's `data.id == message_id` (the real ID) rather than a synthetic `<uuid>_<lineId>_<externalNumber>` value.
4. Print a pass/fail summary in a form that can be pasted directly into the MR description and/or a Jira comment.

### Open item — resolved

The design phase flagged "does Datadog log the full webhook payload" as unconfirmed. Resolved by reading the actual sender, `packages/messaging/infrastructure/domain-adapters/publicApiMessaging/sendMessagingWebhook.ts`, and its axios request interceptor (`loggingAxiosRequestInterceptor.ts`) directly: the full request body (including `data.id`) is only logged, via `logger.warn`, when a request is being *retried* (`axiosRetryConfig && retryCount > 0`). A normal, first-attempt successful webhook send — the expected case for this check — logs nothing containing the payload. **Datadog logs are not a reliable capture mechanism for this.** Approach B (a disposable webhook receiver) is what gets built — `lib/webhook_receiver.py`, not `lib/datadog_lookup.py`. No live Datadog access was needed to resolve this; source inspection was sufficient and is the more reliable method regardless of Datadog MCP availability.

**New prerequisite this implies:** the staging test company's Public API webhook callback URL must be pointed at a persistent webhook.site endpoint (created once, its UUID stored as `WEBHOOK_RECEIVER_UUID` in `.env`) via the QualityHub Overview's own company-integration settings — a one-time manual setup step, not something this project's code does automatically. This mirrors how `STAGING_LEGOS_COMPANY_ID`/`STAGING_LEGOS_LINE_ID` are also manually provisioned, not derived or created by the tool itself.

## Workflow (dev-invoked, two stages — no preview stage)

Backend has no per-MR preview environment (confirmed: no `preview` stage/job anywhere in `example/group/service`'s `.gitlab-ci.yml` or `.gitlab/ci/*`). So unlike Frontend_Test's three stages (local, preview, post-merge), this project has two:

- **local** — run the check against current staging any time during MR review. The code under test isn't deployed yet, so this validates the check's logic and staging reachability, not the fix itself being live.
- **post-merge** — once the EKS deploy job for the merge commit reaches `success` (same kind of check Frontend_Test's skill already does before rerunning post-merge), rerun the same check to confirm the fix is actually live on staging.

`.claude/skills/backend-validation-in-dev/SKILL.md` documents both invocation points. Draft-before-posting still applies: any content written to an MR description or Jira comment is shown in full before posting, no exception for "it's a canary now."

## Credentials

`.env` (gitignored, `.env.example` documents the shape):
- `STAGING_PUBLIC_API_TOKEN` — Public API auth for the staging environment.
- `STAGING_LEGOS_COMPANY_ID`, `STAGING_LEGOS_LINE_ID` — the staging test company/line routed through Legos, provided by the project owner (not derived from any ticket).
- `STAGING_TEST_DESTINATION_NUMBER` — a safe destination number for staging test sends.
- `WEBHOOK_RECEIVER_UUID` — the persistent webhook.site endpoint UUID already registered as the staging test company's Public API webhook callback URL (see "Open item — resolved" above).

## Testing

`lib/public_api_client.py` and `lib/webhook_receiver.py` get unit tests with mocked HTTP calls, covering the pass/fail assertion logic and the denylist guard specifically (a real company ID on the denylist must hard-fail before any network call is made). The check's real value is in being run live against staging, not in isolated unit coverage — unit tests here exist to protect the guard rail and the parsing/assertion logic, not to simulate the live behavior itself.
