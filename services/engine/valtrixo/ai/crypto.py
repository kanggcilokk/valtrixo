"""Encryption of stored AI API keys (AES-256-GCM, key derived from AI_KEY_ENCRYPTION_SECRET).

Keys are decrypted only inside the API process when a request is sent to the provider. They are never
returned by the API or written to logs; the dashboard only ever sees the last four characters.
"""

from __future__ import annotations

import base64
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

PREFIX = "v1:"
MIN_SECRET_LENGTH = 32


class KeyBoxError(RuntimeError):
    pass


class KeyBox:
    def __init__(self, secret: str) -> None:
        if len(secret) < MIN_SECRET_LENGTH:
            raise KeyBoxError(
                f"AI_KEY_ENCRYPTION_SECRET must be at least {MIN_SECRET_LENGTH} characters to store AI keys"
            )
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"valtrixo-ai-keys", info=b"v1").derive(
            secret.encode()
        )
        self._aead = AESGCM(key)

    def encrypt(self, provider: str, plaintext: str) -> str:
        nonce = os.urandom(12)
        ct = self._aead.encrypt(nonce, plaintext.encode(), provider.encode())
        return PREFIX + base64.b64encode(nonce + ct).decode()

    def decrypt(self, provider: str, token: str) -> str:
        if not token.startswith(PREFIX):
            raise KeyBoxError("unknown key format")
        raw = base64.b64decode(token[len(PREFIX) :])
        try:
            return self._aead.decrypt(raw[:12], raw[12:], provider.encode()).decode()
        except InvalidTag as exc:
            raise KeyBoxError(
                "stored key cannot be decrypted: AI_KEY_ENCRYPTION_SECRET changed. Enter the key again."
            ) from exc


def key_hint(key: str) -> str:
    return key[-4:] if len(key) >= 8 else "****"
