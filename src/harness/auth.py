"""Sim Hours Factory contract v1 authentication (Bearer + HMAC-SHA256)."""
from __future__ import annotations

import hashlib
import hmac
import time


class AuthError(Exception):
    """Raised when Bearer token or X-SimHours-Signature verification fails."""


def parse_signature_header(header_value: str) -> tuple[int, str]:
    """Parse `t=<unix seconds>,v1=<hex>` header into (timestamp, v1_hex)."""
    if not header_value or not header_value.strip():
        raise AuthError("Missing X-SimHours-Signature header")

    parts: dict[str, str] = {}
    for segment in header_value.split(","):
        segment = segment.strip()
        if "=" not in segment:
            continue
        k, v = segment.split("=", 1)
        parts[k.strip()] = v.strip()

    if "t" not in parts or "v1" not in parts:
        raise AuthError("Malformed X-SimHours-Signature header")

    try:
        ts = int(parts["t"])
    except ValueError as exc:
        raise AuthError("Invalid timestamp in X-SimHours-Signature") from exc

    sig_hex = parts["v1"].lower()
    if len(sig_hex) != 64:
        raise AuthError("Invalid HMAC signature length")
    try:
        bytes.fromhex(sig_hex)
    except ValueError as exc:
        raise AuthError("Invalid hex signature in X-SimHours-Signature") from exc

    return ts, sig_hex


def compute_signature(secret: str, timestamp: int, raw_body: bytes) -> str:
    """Compute hex HMAC-SHA256 of `<t>.<raw_body>` using secret."""
    payload = f"{timestamp}.".encode("utf-8") + raw_body
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest().lower()


def verify_simhours_request(
    *,
    authorization_header: str | None,
    signature_header: str | None,
    raw_body: bytes,
    secret: str,
    max_age_seconds: int = 300,
    now_ts: float | None = None,
    allow_unsigned_local: bool = False,
) -> None:
    """Verify Bearer token and fresh HMAC-SHA256 signature."""
    if not secret:
        if allow_unsigned_local:
            return
        raise AuthError("Server registration secret is not configured")

    if not authorization_header:
        raise AuthError("Missing Authorization header")

    scheme, _, token = authorization_header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise AuthError("Invalid Authorization scheme; expected Bearer")

    if not hmac.compare_digest(token.strip(), secret):
        raise AuthError("Invalid registration secret")

    ts, provided_sig = parse_signature_header(signature_header or "")
    current_ts = time.time() if now_ts is None else now_ts
    if abs(current_ts - ts) > max_age_seconds:
        raise AuthError("Stale X-SimHours-Signature timestamp")

    expected_sig = compute_signature(secret, ts, raw_body)
    if not hmac.compare_digest(expected_sig, provided_sig):
        raise AuthError("Signature verification failed")
