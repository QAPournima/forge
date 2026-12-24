"""AI-DLC setup: one role-based flow from requirements through reporting."""

from __future__ import annotations

from ondemand.session_sidebar import session_sidebar


def setup_aidlc(service, ide_user: str, email: str, password: str, brief: str = "", auto: bool = False) -> dict:
    """Show the signed-in role's AI-DLC. A brief starts only the first stage that role can run."""
    profile = session_sidebar(service.store, email, password)
    if not profile.get("signed_in"):
        return {"ok": False, "text": profile.get("note") or "Sign in to set up the AI-DLC workflow.", "messages": []}
    stages = profile.get("sdlc") or []
    brief = (brief or "").strip()
    if not brief:
        return {
            "ok": True,
            "text": (
                f"AI-DLC for {profile['role']} is in the sidebar.\n"
                "Run forge aidlc SPEC-12 to start the first stage this role can run."
            ),
            "messages": [],
        }
    start = next((row for row in stages if _can_start(row["action"])), None)
    if start is None:
        return {
            "ok": False,
            "text": "This role can view the AI-DLC. It cannot start a stage.",
            "messages": [],
        }
    from ondemand.ide import run_ide_command
    started = run_ide_command(service, f"specify {brief}", ide_user, auto=auto and _can_approve(start["action"]))
    lines = [
        started.get("text") or "",
        "The next stage waits for the role action in the sidebar.",
    ]
    return {
        "ok": started.get("ok", False),
        "text": "\n".join(line for line in lines if line),
        "messages": started.get("messages") or [],
    }


def _can_start(action: str) -> bool:
    lowered = (action or "").lower()
    return lowered.startswith("run ") or lowered.startswith("plan ") or lowered.startswith("develop ")


def _can_approve(action: str) -> bool:
    return "approve" in (action or "").lower()
