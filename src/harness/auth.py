"""Sim Hours Factory contract v1 authentication (Standard Webhooks + Bearer/HMAC)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import time


class AuthError(Exception):
    """Raised when Standard Webhooks or Bearer+X-SimHours-Signature verification fails."""


def _decode_webhook_key(secret: str) -> bytes:
    """Decode `whsec_<base64>` Standard Webhooks secret or fall back to raw UTF-8 bytes."""
    s = secret.strip()
    if s.startswith("whsec_"):
        b64 = s[6:]
        # Tolerate unpadded base64
        padded = b64 + "=" * (-len(b64) % 4)
        return base64.b64decode(padded.encode("ascii"))
    return s.encode("utf-8")


def compute_standard_webhook_signature(
    secret: str, webhook_id: str, webhook_timestamp: int | str, raw_body: bytes
) -> str:
    """Compute Standard Webhooks signature `v1,<base64 HMAC-SHA256 of '{id}.{ts}.{body}'>`."""
    key = _decode_webhook_key(secret)
    signed = f"{webhook_id}.{webhook_timestamp}.".encode("utf-8") + raw_body
    digest = hmac.new(key, signed, hashlib.sha256).digest()
    return f"v1,{base64.b64encode(digest).decode('ascii')}"


def verify_standard_webhook(
    *,
    webhook_id: str | None,
    webhook_timestamp: str | None,
    webhook_signature: str | None,
    raw_body: bytes,
    secret: str,
    max_age_seconds: int = 300,
    now_ts: float | None = None,
) -> None:
    """Verify Standard Webhooks headers (`webhook-id`, `webhook-timestamp`, `webhook-signature`)."""
    if not secret:
        raise AuthError("Webhook verification secret is not configured")
    if not webhook_id or not webhook_id.strip():
        raise AuthError("Missing webhook-id header")
    if not webhook_timestamp or not webhook_timestamp.strip():
        raise AuthError("Missing webhook-timestamp header")
    if not webhook_signature or not webhook_signature.strip():
        raise AuthError("Missing webhook-signature header")

    try:
        ts = int(webhook_timestamp.strip())
    except ValueError as exc:
        raise AuthError("Invalid webhook-timestamp header") from exc

    current_ts = time.time() if now_ts is None else now_ts
    if abs(current_ts - ts) > max_age_seconds:
        raise AuthError("Stale webhook-timestamp")

    expected = compute_standard_webhook_signature(secret, webhook_id.strip(), ts, raw_body)
    expected_v1 = expected.split(",", 1)[1]

    matched = False
    for token in webhook_signature.strip().split():
        if "," not in token:
            continue
        ver, provided_b64 = token.split(",", 1)
        if ver == "v1" and hmac.compare_digest(expected_v1, provided_b64.strip()):
            matched = True
            break
    if not matched:
        raise AuthError("Standard Webhook signature verification failed")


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
    authorization_header: str | None = None,
    signature_header: str | None = None,
    webhook_id: str | None = None,
    webhook_timestamp: str | None = None,
    webhook_signature: str | None = None,
    raw_body: bytes,
    secret: str,
    max_age_seconds: int = 300,
    now_ts: float | None = None,
    allow_unsigned_local: bool = False,
) -> None:
    """Verify incoming Sim Hours request via Standard Webhooks or Bearer + X-SimHours-Signature."""
    if not secret:
        if allow_unsigned_local:
            return
        raise AuthError("Server registration secret is not configured")

    # Primary Sim Hours live transport: Standard Webhooks headers
    if webhook_id or webhook_timestamp or webhook_signature:
        verify_standard_webhook(
            webhook_id=webhook_id,
            webhook_timestamp=webhook_timestamp,
            webhook_signature=webhook_signature,
            raw_body=raw_body,
            secret=secret,
            max_age_seconds=max_age_seconds,
            now_ts=now_ts,
        )
        return

    # Legacy / unit-test signed Bearer + X-SimHours-Signature
    if not authorization_header:
        raise AuthError("Missing Authorization or webhook-signature header")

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
