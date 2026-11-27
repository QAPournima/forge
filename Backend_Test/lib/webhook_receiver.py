"""Polls a persistent webhook.site endpoint for a newly captured request
-- the caller identifies "new" by snapshotting request UUIDs with
list_request_ids() BEFORE triggering the action that should produce a
webhook, then passing that snapshot to get_webhook_payload() so a request
already sitting there before the trigger is never mistaken for the new one.

get_webhook_payload() also reports how many unseen candidates it found on
the poll iteration where it returned a result. It always returns the first
one (by webhook.site's own newest-first ordering), but if more than one
unseen request showed up in the same window, that's surfaced to the caller
rather than silently picked -- a shared receiver could capture unrelated
traffic (a second event from the same send, or background noise), and a
human reading the check's summary should know when that happened.
"""

import json
import os
import time

import requests

WEBHOOK_SITE_BASE_URL = "https://webhook.site"


class WebhookNotReceivedError(TimeoutError):
    """Raised when no new request is captured before timeout."""


def _fetch_requests(receiver_uuid):
    response = requests.get(
        f"{WEBHOOK_SITE_BASE_URL}/token/{receiver_uuid}/requests",
        params={"sorting": "newest"},
        timeout=10,
    )
    response.raise_for_status()
    return response.json().get("data", [])


def list_request_ids(receiver_uuid=None):
    receiver_uuid = receiver_uuid or os.environ["WEBHOOK_RECEIVER_UUID"]
    return {item["uuid"] for item in _fetch_requests(receiver_uuid)}


def get_webhook_payload(known_request_ids, timeout_s=60, poll_interval_s=2, receiver_uuid=None):
    receiver_uuid = receiver_uuid or os.environ["WEBHOOK_RECEIVER_UUID"]
    deadline = time.monotonic() + timeout_s

    while time.monotonic() < deadline:
        captured = _fetch_requests(receiver_uuid)
        unseen_payloads = []
        for item in captured:
            if item.get("uuid") in known_request_ids:
                continue
            payload = _parse_content(item.get("content"))
            if payload:
                unseen_payloads.append(payload)

        if unseen_payloads:
            return unseen_payloads[0], len(unseen_payloads)

        time.sleep(poll_interval_s)

    raise WebhookNotReceivedError(f"No new webhook payload captured within {timeout_s}s.")


def _parse_content(content):
    if not content:
        return None
    try:
        return json.loads(content)
    except (ValueError, TypeError):
        return None
