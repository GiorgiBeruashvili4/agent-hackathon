"""Ed25519 signing helpers and deterministic JSON serialization."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from typing import Any

from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey, VerifyKey

ED25519_SEED_BYTES = 32
ED25519_PUBLIC_KEY_BYTES = 32
ED25519_SIGNATURE_BYTES = 64


def canonical_json(value: Mapping[str, Any]) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def decode_base64_key(value: str, expected_length: int) -> bytes:
    try:
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        raise ValueError("Ed25519 key or signature is not valid base64.") from None
    if len(decoded) != expected_length:
        raise ValueError("Ed25519 key or signature has an invalid length.")
    return decoded


def sign_ed25519(seed_base64: str, message: bytes) -> str:
    seed = decode_base64_key(seed_base64, ED25519_SEED_BYTES)
    return base64.b64encode(SigningKey(seed).sign(message).signature).decode("ascii")


def verify_ed25519(public_key_base64: str, message: bytes, signature_base64: str) -> bool:
    try:
        public_key = decode_base64_key(public_key_base64, ED25519_PUBLIC_KEY_BYTES)
        signature = decode_base64_key(signature_base64, ED25519_SIGNATURE_BYTES)
        VerifyKey(public_key).verify(message, signature)
    except (BadSignatureError, ValueError, TypeError):
        return False
    return True
