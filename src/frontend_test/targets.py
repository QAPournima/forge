"""Canary targets: which company/line/number/agent each scenario runs against.

Shape mirrors messaging-observability's own CanaryTarget (targets.ts) for
consistency, ported as a concept, not imported as code.

Data source note (2026-09-19): these are the Backend Test's own existing
targets (company 509/Twilio, 206650/Bandwidth), reused here as a deliberate,
documented short-term tradeoff to hit the initial local-testing timeline --
see the architecture doc's decisions table. The original plan called for a
dedicated, fresh test company to avoid state/traffic collision with the
Backend Test and to avoid inheriting its carrier trust-tier history;
migrate to that once provisioned. Do not treat these as the final targets.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class CanaryTarget:
    use_case: str
    company_id: int | None
    line_id: int | None
    line_phone_number: str | None
    external_number: str | None
    agent_id: int | None
    external_participants: tuple[str, ...] = field(default_factory=tuple)
    carrier: str = "unknown"


TARGETS: dict[str, CanaryTarget] = {
    "send_sms_native_twilio": CanaryTarget(
        use_case="send_sms_native_twilio",
        company_id=509,
        line_id=32565,
        line_phone_number="+15550001005",
        external_number="+15550001006",
        agent_id=46667,
        carrier="twilio",
    ),
    "send_sms_native_bandwidth": CanaryTarget(
        use_case="send_sms_native_bandwidth",
        company_id=206650,
        line_id=49459,
        line_phone_number="+15550001006",
        external_number="+15550001005",
        agent_id=289335,
        carrier="bandwidth",
    ),
    "send_mms_native_twilio": CanaryTarget(
        use_case="send_mms_native_twilio",
        company_id=509,
        line_id=32565,
        line_phone_number="+15550001005",
        external_number="+15550001006",
        agent_id=46667,
        carrier="twilio",
    ),
    "send_mms_native_bandwidth": CanaryTarget(
        use_case="send_mms_native_bandwidth",
        company_id=206650,
        line_id=49459,
        line_phone_number="+15550001006",
        external_number="+15550001005",
        agent_id=289335,
        carrier="bandwidth",
    ),
    "send_group_message_native_twilio": CanaryTarget(
        use_case="send_group_message_native_twilio",
        company_id=509,
        line_id=32565,
        line_phone_number="+15550001005",
        external_number="+15550001006",
        agent_id=46667,
        external_participants=("+15550001006", "+15550001007"),
        carrier="twilio",
    ),
    "send_whatsapp": CanaryTarget(
        use_case="send_whatsapp",
        company_id=206650,
        line_id=48366,
        line_phone_number="+15550001007",
        # FLAGGED, not confirmed: source data was "+44 07774793209". Naive
        # concatenation gives +15550001011, which has an extra digit vs
        # proper E.164 (+15550001008 -- UK drops the leading 0 after the
        # country code). Using the corrected form here; confirm against the
        # real account before relying on this for an actual send.
        external_number="+15550001008",
        agent_id=289335,
        carrier="whatsapp",
    ),
    # Not provisioned / not in scope yet (public API is explicitly out of
    # scope for this UI-driven canary; legos and esim handset are lower
    # priority per the phased plan) -- left as None targets rather than
    # omitted, so a lookup miss is visible in code, not just absent.
    "send_sms_legos": None,
    "send_mms_legos": None,
    "send_sms_public_api_native_twilio": None,
    "send_sms_public_api_native_bandwidth": None,
    "send_sms_public_api_native_legos": None,
    "send_sms_public_api_twilio": None,
    "send_sms_public_api_bandwidth": None,
    "send_sms_public_api_legos": None,
    "send_sms_esim_handset": None,
}


def get_target(use_case: str) -> CanaryTarget | None:
    if use_case not in TARGETS:
        raise KeyError(f"Unknown use case: {use_case!r} -- not in TARGETS at all")
    return TARGETS[use_case]
