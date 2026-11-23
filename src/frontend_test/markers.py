"""Execution-marker protocol for correlating a sent test message back to the run that sent it.

Ported from messaging-observability's packages/canary-protocol/src/markers.ts
(the ping/pong pair) and services/messaging-canary-consumer/src/use-cases/process-canary-message.ts
(the bare-UUID extraction, there called findExecutionId). Copied and owned here rather than
imported, so a change in that repo can never silently affect this one.
"""

import re

UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"

_PING_RE = re.compile(rf"^ping\s+({UUID_RE})$", re.IGNORECASE)
_PONG_RE = re.compile(rf"^pong\s+({UUID_RE})$", re.IGNORECASE)
_UUID_SEARCH_RE = re.compile(UUID_RE, re.IGNORECASE)


def ping_text(execution_id: str) -> str:
    return f"ping {execution_id}"


def pong_text(execution_id: str) -> str:
    return f"pong {execution_id}"


def parse_ping(text: str | None) -> str | None:
    if text is None:
        return None
    match = _PING_RE.match(text.strip())
    return match.group(1).lower() if match else None


def parse_pong(text: str | None) -> str | None:
    if text is None:
        return None
    match = _PONG_RE.match(text.strip())
    return match.group(1).lower() if match else None


def find_execution_id(text: str | None) -> str | None:
    """Extract a bare execution-id UUID from anywhere in the text.

    Used for the plain (non ping/pong) scenarios, where the message body is
    just the execution id itself.
    """
    if text is None:
        return None
    match = _UUID_SEARCH_RE.search(text)
    return match.group(0).lower() if match else None
