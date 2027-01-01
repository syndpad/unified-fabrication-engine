"""Subscription token gate for Gafy AI Engine.

Offery (the payment/subscription source of truth) issues a short-lived
HMAC-SHA256 signed token and links the subscriber to:

    https://<engine-host>/?token=<token>

The engine verifies the token server-side before processing or downloads.
The shared secret comes from the GAFY_TOKEN_SECRET environment variable or
Streamlit secrets -- never hardcode it, never commit it.

Token format: base64url(json_payload) + "." + base64url(hmac_sha256)
Payload: {"sub": user_id, "plan": plan, "iat": epoch, "exp": epoch, "jti": id}
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def get_secret() -> str | None:
    """Secret from env, else Streamlit secrets (if streamlit is importable)."""
    secret = os.environ.get("GAFY_TOKEN_SECRET", "").strip()
    if secret:
        return secret
    try:
        import streamlit as st

        secret = str(st.secrets.get("GAFY_TOKEN_SECRET", "")).strip()
        return secret or None
    except Exception:
        return None


def issue_token(user_id: str, plan: str, secret: str, ttl_seconds: int = 900) -> str:
    """Mint a token. Offery mirrors this exact algorithm when issuing links."""
    if not secret:
        raise ValueError("secret is required")
    now = int(time.time())
    payload = {
        "sub": str(user_id),
        "plan": str(plan),
        "iat": now,
        "exp": now + int(ttl_seconds),
        "jti": secrets.token_hex(8),
    }
    body = _b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64encode(sig)}"


def verify_token(token: str | None, secret: str | None) -> tuple[bool, dict | None, str]:
    """Return (ok, payload, reason). reason: ok|no_secret|missing|malformed|bad_signature|expired."""
    if not secret:
        return False, None, "no_secret"
    if not token:
        return False, None, "missing"
    try:
        body, sig_text = token.split(".", 1)
        expected = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64decode(sig_text)):
            return False, None, "bad_signature"
        payload = json.loads(_b64decode(body).decode("utf-8"))
    except Exception:
        return False, None, "malformed"
    if int(payload.get("exp", 0)) <= int(time.time()):
        return False, payload, "expired"
    if not payload.get("sub"):
        return False, payload, "malformed"
    return True, payload, "ok"
