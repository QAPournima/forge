"""Reusable Public API send/webhook round-trip check, parameterized by
carrier. Sends a real message via both Public API send paths -- the proxy
endpoint (/messages/send) and the native endpoint (/messages/native/send) --
and confirms a webhook actually arrives for each.

Unlike checks/mes_5291_legos_webhook_id.py, this isn't tied to one ticket's
bug -- it's general multi-carrier coverage for the Public API surface, reused
across whatever carrier's staging target is confirmed working. Legos has no
confirmed staging target (see .env.example), so it's not in CARRIER_ENV_PREFIXES.
"""

import os
import sys

from lib.public_api_client import send_message, send_native_message
from lib.webhook_receiver import WebhookNotReceivedError, get_webhook_payload, list_request_ids

CARRIER_ENV_PREFIXES = {
    "twilio": "STAGING_TWILIO",
    "bandwidth": "STAGING_BANDWIDTH",
}

def run(carrier):
    prefix = CARRIER_ENV_PREFIXES[carrier]
    company_id = os.environ[f"{prefix}_COMPANY_ID"]
    line_id = os.environ[f"{prefix}_LINE_ID"]
    to_number = os.environ[f"{prefix}_TEST_DESTINATION_NUMBER"]

    # Looked up fresh here (not module-level) so tests can @patch
    # send_message/send_native_message on this module -- a module-level
    # tuple would capture the original, unpatched function objects.
    send_paths = (("proxy", send_message), ("native", send_native_message))

    results = []
    for label, send_fn in send_paths:
        known_request_ids = list_request_ids()
        message_id = send_fn(
            company_id=company_id,
            line_id=line_id,
            to_number=to_number,
            body=f"Backend_Test {carrier} {label} roundtrip check",
        )
        try:
            payload, unseen_count = get_webhook_payload(known_request_ids, timeout_s=60)
            detail = f"webhook received for message_id={message_id!r}"
            if unseen_count > 1:
                detail += f"\n  WARNING: {unseen_count} new webhook requests captured in this window."
            results.append((label, True, message_id, detail))
        except WebhookNotReceivedError as error:
            results.append((label, False, message_id, str(error)))

    return _summary(carrier, results)


def _summary(carrier, results):
    overall_passed = all(passed for _, passed, _, _ in results)
    lines = [f"{carrier} roundtrip: {'PASS' if overall_passed else 'FAIL'}"]
    for label, passed, message_id, detail in results:
        status = "PASS" if passed else "FAIL"
        lines.append(f"[{label}] {status} -- message_id: {message_id}\n{detail}")
    return "\n".join(lines)


if __name__ == "__main__":
    carrier = sys.argv[1] if len(sys.argv) > 1 else None
    if carrier not in CARRIER_ENV_PREFIXES:
        print(f"Usage: python -m checks.public_api_send_roundtrip <{'|'.join(CARRIER_ENV_PREFIXES)}>")
        sys.exit(2)

    from dotenv import load_dotenv

    load_dotenv()
    result = run(carrier)
    print(result)
    sys.exit(0 if result.splitlines()[0].endswith("PASS") else 1)
