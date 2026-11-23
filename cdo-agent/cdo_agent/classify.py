"""Decide what kind of request a ticket is (one Haiku call)."""

from __future__ import annotations

import json
import re

TYPES = ("bug", "question", "operational", "data_change", "unsure")

# Deterministic data-change check. Customer data changes are always done by a human, never the bot, so this
# aims at request phrasing (polite or imperative) and flags when unsure; bug reports that merely describe
# behaviour ("messages disappear", "a contact was deleted") do not match.
_VERB = r"(?:delete|remove|erase|purge|wipe|anonymi[sz]e|update|change|edit|modify|restore|recover|export|merge)"
_OBJ = (r"(?:customer data|account data|data|messages?|conversations?|threads?|contacts?|numbers?|users?|"
        r"accounts?|records?)")
_ASK = (r"(?:please|pls|kindly|can you|could you|would you|can we|could we|can someone|could someone|"
        r"(?:need|needs|want|wants|have|has|asked|asking|ask|us|you|someone)\s+to)")
_DATA_CHANGE = [re.compile(p, re.IGNORECASE) for p in (
    rf"\b{_ASK}\s+(?:\w+\s+){{0,2}}{_VERB}\b(?:\W+\w+){{0,6}}?\W+{_OBJ}\b",   # "can you update the contact's number"
    rf"\b{_ASK}\s+(?:delete|remove|erase|purge|wipe|anonymi[sz]e|restore|recover)\b",  # "can you remove", "need to delete"
    rf"\b{_ASK}\s+{_VERB}\s+the\s*$",                                               # "could you update the"
    rf"(?:^|[.!?:\n]\s*|-\s*)(?:(?:also|then|and|now|just|first|next)\s+)?{_VERB}\s+(?:\w+['’]?\w*\s+){{0,3}}{_OBJ}\b",         # "delete the messages", "remove these conversations"
    r"\b(?:erase|erasure|purge|wipe|anonymi[sz]e)\b",                                  # "erase", "GDPR erasure request"
    r"\bgdpr\b|right to be forgotten|data (?:deletion|removal)|(?:deletion|removal) request",
    rf"\b(?:wants?|wanted|asks?|asked|requests?|requested|would like|needs?)\b(?:\W+(?!(?:know|why|how|understand|whether|if)\b)\w+){{0,5}}?\W+{_OBJ}"
    r"(?:\W+\w+){0,3}?\W+(?:deleted|removed|erased|purged|wiped|anonymi[sz]ed|updated|changed|restored|exported)\b",
    # "the customer wants their conversation history deleted"
)]


def data_change_request(text: str) -> str | None:
    """The phrase that shows the text asks someone to change, delete or export customer data, else None."""
    for rx in _DATA_CHANGE:
        m = rx.search(text or "")
        if m:
            return m.group(0).strip()
    return None


def short_reason(reason: str) -> str:
    """A model-written reason for use inside parentheses: no trailing period, comma or stray closing bracket."""
    text = re.sub(r"[\s.;:,]+$", "", (reason or "").strip())
    while text.endswith(")") and text.count(")") > text.count("("):
        text = re.sub(r"[\s.;:,]+$", "", text[:-1])
    return text


def build_prompt(brief: str) -> str:
    return f"""Classify this support/CDO ticket. Read-only: do not use any tools.

Types:
- bug: something behaves wrongly or unexpectedly and may need a code fix.
- question: asks for information or an explanation (how something works, whether behaviour is expected).
- operational: asks someone to do another admin task: enable a feature or flag, change config, anything needing production database or admin tools.
- data_change: asks someone to delete, update, restore, anonymise or export customer data, messages, conversations, contacts or accounts, on staging or production. Always handled by a human.
- unsure: mixed or unclear.

Ticket:
{brief}

Reply with JSON only: {{"type": "bug|question|operational|data_change|unsure", "reason": "<one short sentence>"}}"""


def parse(text: str) -> tuple[str, str]:
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start:end + 1]) if start != -1 and end > start else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict):
        return "unsure", "could not read the classification"
    kind = str(data.get("type", "")).lower()
    reason = str(data.get("reason", "")).strip()
    if kind not in TYPES:
        return "unsure", f"unknown type '{kind}': {reason}"
    return kind, reason
