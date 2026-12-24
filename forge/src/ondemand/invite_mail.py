"""Send invitation email when SMTP is configured. The accept token is never written to logs."""

from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage

log = logging.getLogger("ondemand")


def send_invitation(email: str, accept_url: str) -> bool:
    host = os.environ.get("FORGE_SMTP_HOST", "").strip()
    if not host:
        return False
    sender = os.environ.get("FORGE_SMTP_FROM", "").strip() or os.environ.get("FORGE_ADMIN_EMAIL", "").strip()
    if not sender:
        log.info("invitation email skipped because FORGE_SMTP_FROM is empty")
        return False
    message = EmailMessage()
    message["Subject"] = "FORGE invitation"
    message["From"] = sender
    message["To"] = email
    message.set_content(
        "You have been invited to FORGE.\n\n"
        f"Accept the invitation: {accept_url}\n\n"
        "This link expires in 1 hour.\n"
    )
    port = int(os.environ.get("FORGE_SMTP_PORT", "587"))
    username = os.environ.get("FORGE_SMTP_USER", "")
    password = os.environ.get("FORGE_SMTP_PASSWORD", "")
    try:
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            smtp.starttls()
            if username:
                smtp.login(username, password)
            smtp.send_message(message)
    except Exception:
        log.exception("invitation email failed")
        return False
    log.info("invitation email sent")
    return True
