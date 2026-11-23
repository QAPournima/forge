"""Placeholder targets for genuine carrier/backend-level error cases --
distinct from the frontend validation errors already covered (oversized
attachment, wrong file type), which are pure [UI] checks that never touch
a carrier at all.

These represent conditions where the FRONTEND accepts the send (correct
type, correct size, correct format) but the carrier or QualityHub's own
backend rejects it downstream -- e.g. an invalid/unreachable destination
number, or WhatsApp content that violates policy (a real auto-reply seen
live this session, from a template testing this exact case, reads: "this
template should be rejected as I'm asking confidential data like IBAN,
and Credit card... there is a shortener link" -- strong evidence QualityHub/
WhatsApp does reject certain content patterns, just not yet confirmed
which ones or how the rejection surfaces in Storefront's own UI).

Per user feedback (2026-09-20): scaffolded now with real test data
intentionally left as None, using the same skip-until-provisioned pattern
as targets.py's Legos entries. Do NOT guess at scenario selectors/UI
behavior for these without live-exploring the real condition first, same
discipline as every other scenario in this project -- once real
known-bad numbers/content are provided, explore live, confirm the actual
resulting UI state (frontend block vs. delayed backend rejection vs.
something else), THEN write the scenario.
"""

import os
from dataclasses import dataclass

from dotenv import load_dotenv


@dataclass(frozen=True)
class CarrierErrorTarget:
    description: str
    company_id: int | None
    line_id: int | None
    line_phone_number: str | None
    bad_destination_number: str | None
    agent_id: int | None
    # For the bad-number cases, this IS the bad number (a new conversation is
    # started to it). For the content-policy case, this is an EXISTING valid
    # WhatsApp conversation's number instead -- the number itself is fine,
    # only the message content is bad.
    external_number: str | None = None
    policy_violating_content: str | None = None  # message text to send, for content (not number) rejections
    expected_error_hint: str | None = None  # free text, filled in once the real behavior is confirmed live


_loaded = False


def _ensure_loaded() -> None:
    global _loaded
    if not _loaded:
        load_dotenv()
        _loaded = True


def _build_targets() -> dict[str, "CarrierErrorTarget | None"]:
    """Reads real known-bad values from .env (see .env.example) --
    reuses the existing agent/line already set up for the corresponding
    channel (46667/Twilio for SMS/MMS, 289335/Bandwidth+WhatsApp for
    WhatsApp); only the bad number/content itself is new, per-scenario
    data. Each entry stays None (test skips) until its env var is set."""
    _ensure_loaded()

    def _env(name: str) -> str | None:
        # .strip() defensively -- a stray leading/trailing space in .env
        # (e.g. "= +15550001012") isn't reliably stripped by every
        # python-dotenv version, and a phone number with a leading space
        # would silently fail to match/fill correctly.
        value = os.environ.get(name)
        return value.strip() or None if value else None

    sms_bad_number = _env("CARRIER_ERROR_SMS_BAD_DESTINATION_NUMBER")
    mms_bad_number = _env("CARRIER_ERROR_MMS_BAD_DESTINATION_NUMBER")
    whatsapp_bad_number = _env("CARRIER_ERROR_WHATSAPP_BAD_DESTINATION_NUMBER")
    whatsapp_bad_content = _env("CARRIER_ERROR_WHATSAPP_POLICY_VIOLATING_CONTENT")

    return {
        "send_sms_invalid_destination_error": (
            CarrierErrorTarget(
                description="SMS to a genuinely bad/unreachable destination number",
                company_id=509,
                line_id=32565,
                line_phone_number="+15550001005",
                bad_destination_number=sms_bad_number,
                agent_id=46667,
                external_number=sms_bad_number,
            )
            if sms_bad_number
            else None
        ),
        "send_mms_invalid_destination_error": (
            CarrierErrorTarget(
                description="MMS to a genuinely bad/unreachable destination number",
                company_id=509,
                line_id=32565,
                line_phone_number="+15550001005",
                bad_destination_number=mms_bad_number,
                agent_id=46667,
                external_number=mms_bad_number,
            )
            if mms_bad_number
            else None
        ),
        "send_whatsapp_invalid_destination_error": (
            CarrierErrorTarget(
                description="WhatsApp to a genuinely bad/unreachable destination number",
                company_id=206650,
                line_id=48366,
                line_phone_number="+15550001007",
                bad_destination_number=whatsapp_bad_number,
                agent_id=289335,
                external_number=whatsapp_bad_number,
            )
            if whatsapp_bad_number
            else None
        ),
        "send_whatsapp_content_policy_error": (
            CarrierErrorTarget(
                description="WhatsApp message content that violates content policy",
                company_id=206650,
                line_id=48366,
                line_phone_number="+15550001007",
                bad_destination_number=None,  # sent to an existing valid conversation, not a bad number
                agent_id=289335,
                # Reuses the same existing, known-good WhatsApp conversation
                # partner as targets.py's own "send_whatsapp" target.
                external_number="+15550001008",
                policy_violating_content=whatsapp_bad_content,
            )
            if whatsapp_bad_content
            else None
        ),
    }


def get_carrier_error_target(use_case: str) -> CarrierErrorTarget | None:
    targets = _build_targets()
    if use_case not in targets:
        raise KeyError(f"Unknown carrier error use case: {use_case!r} -- not in CARRIER_ERROR_TARGETS at all")
    return targets[use_case]
