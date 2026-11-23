"""Loads agent login credentials from .env, keyed by agent_id so they map
directly to targets.py. Never hardcode credentials here or anywhere else in
this repo -- see .env.example for the expected format.
"""

import os

from dotenv import load_dotenv

from .runner import AgentAccount

_loaded = False


def _ensure_loaded() -> None:
    global _loaded
    if not _loaded:
        load_dotenv()
        _loaded = True


def get_agent_account(agent_id: int, label: str) -> AgentAccount:
    """label is used for logs and the per-account session-state filename
    (e.g. "sms_twilio_agent") -- pick something readable, it doesn't need to
    match anything else."""
    _ensure_loaded()
    email = os.environ.get(f"AGENT_{agent_id}_EMAIL")
    password = os.environ.get(f"AGENT_{agent_id}_PASSWORD")
    if not email or not password:
        raise RuntimeError(
            f"Missing AGENT_{agent_id}_EMAIL / AGENT_{agent_id}_PASSWORD in .env "
            f"-- copy .env.example to .env and fill in agent {agent_id}'s credentials"
        )
    return AgentAccount(email=email, password=password, label=label, agent_id=agent_id)
