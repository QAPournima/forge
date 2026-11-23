"""Scenario-name -> report category mapping. Split out from slack_notifier.py
(2026-09-22) so html_report.py can group results the same way Slack does
without slack_notifier.py and html_report.py importing each other.
"""

from .runner import ScenarioResult

# Carriers whose scenarios get their own category label instead of being
# lumped under the generic "sms/mms" bucket -- per user feedback
# (2026-09-20): a carrier not yet provisioned (e.g. Legos, currently
# always skipped) needs to read as its own line in the report so the
# pending gap is obvious at a glance, not buried inside an otherwise-normal
# "sms/mms" summary. Twilio/Bandwidth stay under the shared "sms/mms"
# category since they're both live and passing -- only carriers worth
# calling out on their own go here.
_CALLED_OUT_CARRIERS = ["legos"]


def category_label(scenario_name: str) -> str:
    """Per-scenario category prefix so a reader (Slack, or the HTML
    report) can tell at a glance which part of the canary a result is
    about, without opening it.

    Group message gets its own category, split out from sms/mms -- per
    user feedback (2026-09-20), it's a genuinely different workflow (group
    creation/lookup, multi-participant), same reasoning WhatsApp already
    had its own category for."""
    if "inbox_settings_category_visibility" in scenario_name:
        # Pure UI check, no message sent -- same reasoning as the others:
        # must be checked before the "whatsapp" branch.
        return "Frontend_Test - inbox settings category visibility"
    if "ui_layout_correctness" in scenario_name:
        # Pure geometry check, no message sent -- same reasoning as
        # channel_icon below: must be checked before the "whatsapp" branch.
        return "Frontend_Test - ui layout correctness"
    if "channel_icon" in scenario_name:
        # Pure UI check (no message sent) -- must be checked BEFORE the
        # "whatsapp" branch below, since message_bubble_channel_icon_whatsapp
        # would otherwise match that substring and get mistaken for
        # an actual WhatsApp send failure, per user feedback (2026-09-22).
        return "Frontend_Test - message bubble channel icon"
    if scenario_name.startswith("aima_connect_number"):
        # Overview AI Messaging agent Connect number draft/publish (MES-5326) --
        # matches no channel keyword, so it would otherwise fall to "sms/mms".
        return "Frontend_Test - overview aima connect number"
    if "whatsapp_template_crud" in scenario_name:
        # Overview (not Storefront) WhatsApp template create/delete -- must be
        # checked before the generic "template_crud" branch below, which
        # would otherwise file it as an SMS template check.
        return "Frontend_Test - overview whatsapp template crud"
    if "template_crud" in scenario_name:
        # SMS/MMS template create/edit/delete -- not a send at all, must be
        # checked before the generic "sms/mms" fallback below.
        return "Frontend_Test - sms template crud"
    if "template_conditional_enablement" in scenario_name:
        # WhatsApp's service-window locked/free-text UI check + select+send
        # an approved template -- must be checked BEFORE the "whatsapp"
        # branch below, since "whatsapp_template_conditional_enablement_*"
        # would otherwise match that substring and get mistaken for
        # a generic WhatsApp send failure.
        return "Frontend_Test - whatsapp template conditional enablement"
    if "username_only_contact" in scenario_name:
        # Pure UI/validation check (header + info popover + disabled
        # Send) on a WhatsApp contact who only shared a username -- no
        # message is actually sent, must be checked before the generic
        # "whatsapp" branch below.
        return "Frontend_Test - whatsapp username only contact"
    if "error" in scenario_name:
        # Must be checked BEFORE the generic "whatsapp" branch below --
        # carrier/backend-level error cases like
        # send_whatsapp_invalid_destination_error and
        # send_whatsapp_content_policy_error contain "whatsapp" as a
        # substring and would otherwise be mistaken for a
        # generic WhatsApp send failure instead of an error case.
        return "Frontend_Test - error msg"
    if "audio_caption_split" in scenario_name:
        # MES-3535 regression: WhatsApp audio+caption sequencing (and the
        # audio-fails-so-suppress-the-text guard) -- must be checked before
        # the generic "whatsapp" branch below, since this name contains
        # "whatsapp" as a substring.
        return "Frontend_Test - whatsapp audio caption split"
    if "whatsapp" in scenario_name:
        # " - whatsapp" (with the same separator every other category
        # uses), not the earlier "-whatsapp" (no separator) -- normalized
        # for consistency, per user feedback (2026-09-22).
        return "Frontend_Test - whatsapp"
    if "group_creation_reduced_view" in scenario_name or "group_creation_breakpoint_staleness" in scenario_name:
        # Pure UI/viewport regression (MES-5235), no message sent -- must
        # be checked before the generic "group" branch below, since both
        # names contain "group" as a substring.
        return "Frontend_Test - group creation reduced view"
    if "group" in scenario_name:
        return "Frontend_Test - group message"
    if "filters" in scenario_name:
        # Pure UI regression (chips/scroll/sort, no message sent) -- not an
        # sms/mms send at all, per user feedback (2026-09-20).
        return "Frontend_Test - messaging tab category and filters"
    for carrier in _CALLED_OUT_CARRIERS:
        if carrier in scenario_name:
            return f"Frontend_Test - {carrier} - sms/mms"
    return "Frontend_Test - sms/mms"


def group_results_by_category(results: list[ScenarioResult]) -> dict[str, list[ScenarioResult]]:
    """Groups by category regardless of input order, so a batch that mixes
    scenario types (e.g. SMS/MMS/group message alongside WhatsApp) never
    produces a summary labeled with only the first result's category while
    a differently-categorized result sits elsewhere -- confirmed live
    (2026-09-19) that this exact mismatch happened."""
    grouped: dict[str, list[ScenarioResult]] = {}
    for result in results:
        grouped.setdefault(category_label(result.scenario_name), []).append(result)
    return grouped
