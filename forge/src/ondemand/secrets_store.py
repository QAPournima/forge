"""Encrypt customer credentials at rest. Plaintext keys never leave this module except to a provider call."""

from __future__ import annotations

import base64
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken


class CredentialError(Exception):
    pass


def _fernet() -> Fernet:
    raw = os.environ.get("FORGE_CREDENTIAL_KEY", "").strip()
    if not raw:
        raise CredentialError("FORGE_CREDENTIAL_KEY is not set.")
    digest = hashlib.sha256(raw.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(value: str) -> str:
    if not value:
        raise CredentialError("A credential is required.")
    return _fernet().encrypt(value.encode()).decode()


def decrypt_secret(ciphertext: str) -> str:
    try:
        return _fernet().decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:
        raise CredentialError("The stored credential could not be decrypted.") from exc


def fingerprint(value: str) -> str:
    digest = hashlib.sha256(value.encode()).hexdigest()
    return digest[:12]
