"""One-off live check for MES-5291: confirms a Legos-routed message's
outbound webhook carries the real QualityHub message id in data.id, not a
synthetic <uuid>_<lineId>_<externalNumber> placeholder.

Run this against staging only -- see lib/public_api_client.py's denylist
guard for the concrete safety mechanism preventing accidental production use.
"""

import os
import sys

from lib.public_api_client import send_message
from lib.webhook_receiver import WebhookNotReceivedError, get_webhook_payload, list_request_ids


def run():
    company_id = os.environ["STAGING_LEGOS_COMPANY_ID"]
    line_id = os.environ["STAGING_LEGOS_LINE_ID"]
    to_number = os.environ["STAGING_TEST_DESTINATION_NUMBER"]

    known_request_ids = list_request_ids()

    message_id = send_message(
        company_id=company_id,
        line_id=line_id,
        to_number=to_number,
        body="Backend_Test MES-5291 check",
    )

    try:
        payload, unseen_count = get_webhook_payload(known_request_ids, timeout_s=60)
    except WebhookNotReceivedError as error:
        return _summary(passed=False, message_id=message_id, detail=str(error))

    actual_id = payload.get("data", {}).get("id")
    passed = actual_id == message_id
    detail = (
        f"webhook data.id ({actual_id!r}) matches the real message_id ({message_id!r})"
        if passed
        else f"webhook data.id ({actual_id!r}) does NOT match the real message_id ({message_id!r})"
    )
    if unseen_count > 1:
        detail += (
            f"\nWARNING: {unseen_count} new webhook requests were captured in this window "
            "(not just this send's) -- this result may be picking up unrelated traffic. "
            "Treat it with caution."
        )
    return _summary(passed=passed, message_id=message_id, detail=detail)


def _summary(passed, message_id, detail):
    status = "PASS" if passed else "FAIL"
    return f"MES-5291 check: {status}\nmessage_id: {message_id}\n{detail}"


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv()
    result = run()
    print(result)
    sys.exit(0 if result.splitlines()[0] == "MES-5291 check: PASS" else 1)
