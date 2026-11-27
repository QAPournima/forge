"""Sends a real message via the staging Public API. Hard-fails before any
network call if the configured company or line is a known real (non-staging)
account -- see DENYLISTED_COMPANY_IDS and DENYLISTED_LINE_IDS.

The send is routed purely by line_id (/v1/numbers/{line_id}/messages/send)
-- company_id is never sent to the API -- so the line_id denylist is the
guard that actually matters at the network boundary; the company_id
denylist is kept as a defense-in-depth check on the configured account.
"""

import os

import requests

DENYLISTED_COMPANY_IDS = {"488261"}
DENYLISTED_LINE_IDS = {"810742"}


class DenylistedCompanyError(Exception):
    """Raised when a configured company_id or line_id matches a known real account."""


def send_message(company_id, line_id, to_number, body, base_url=None, api_id=None, api_token=None):
    return _post_send(
        "messages/send", company_id, line_id, to_number, body, base_url, api_id, api_token
    )


def send_native_message(company_id, line_id, to_number, body, base_url=None, api_id=None, api_token=None):
    return _post_send(
        "messages/native/send", company_id, line_id, to_number, body, base_url, api_id, api_token
    )


def _post_send(path, company_id, line_id, to_number, body, base_url, api_id, api_token):
    if str(company_id) in DENYLISTED_COMPANY_IDS:
        raise DenylistedCompanyError(
            f"Refusing to send: company_id {company_id} is on the denylist "
            "of known real (non-staging) accounts."
        )
    if str(line_id) in DENYLISTED_LINE_IDS:
        raise DenylistedCompanyError(
            f"Refusing to send: line_id {line_id} is on the denylist "
            "of known real (non-staging) lines."
        )

    base_url = base_url or os.environ["STAGING_PUBLIC_API_BASE_URL"]
    api_id = api_id or os.environ["STAGING_PUBLIC_API_ID"]
    api_token = api_token or os.environ["STAGING_PUBLIC_API_TOKEN"]

    response = requests.post(
        f"{base_url}/v1/numbers/{line_id}/{path}",
        json={"to": to_number, "body": body},
        auth=(api_id, api_token),
        timeout=10,
    )
    response.raise_for_status()
    return response.json()["message"]["id"]
