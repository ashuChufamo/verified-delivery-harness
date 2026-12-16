import time
import pytest

from harness.auth import (
    AuthError,
    compute_signature,
    compute_standard_webhook_signature,
    verify_simhours_request,
)


def test_valid_bearer_and_hmac():
    secret = "test-secret-123"
    body = b'{"jsonrpc":"2.0","id":1,"method":"tools/call"}'
    ts = int(time.time())
    sig = compute_signature(secret, ts, body)
    verify_simhours_request(
        authorization_header=f"Bearer {secret}",
        signature_header=f"t={ts},v1={sig}",
        raw_body=body,
        secret=secret,
        now_ts=ts,
    )


def test_valid_standard_webhook_whsec():
    secret = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
    body = b'{"jsonrpc":"2.0","id":1,"method":"tools/call"}'
    wh_id = "msg_123"
    ts = int(time.time())
    sig = compute_standard_webhook_signature(secret, wh_id, ts, body)
    verify_simhours_request(
        webhook_id=wh_id,
        webhook_timestamp=str(ts),
        webhook_signature=sig,
        raw_body=body,
        secret=secret,
        now_ts=ts,
    )
    # Wrong signature & 1-hour-old timestamp must reject
    with pytest.raises(AuthError):
        verify_simhours_request(
            webhook_id=wh_id,
            webhook_timestamp=str(ts),
            webhook_signature="v1,invalid",
            raw_body=body,
            secret=secret,
            now_ts=ts,
        )
    with pytest.raises(AuthError):
        verify_simhours_request(
            webhook_id=wh_id,
            webhook_timestamp=str(ts - 3600),
            webhook_signature=compute_standard_webhook_signature(secret, wh_id, ts - 3600, body),
            raw_body=body,
            secret=secret,
            now_ts=ts,
        )


def test_rejects_bad_bearer():
    body = b"{}"
    ts = int(time.time())
    sig = compute_signature("right", ts, body)
    with pytest.raises(AuthError):
        verify_simhours_request(
            authorization_header="Bearer wrong",
            signature_header=f"t={ts},v1={sig}",
            raw_body=body,
            secret="right",
            now_ts=ts,
        )


def test_rejects_tampered_body():
    secret = "s"
    ts = int(time.time())
    sig = compute_signature(secret, ts, b'{"a":1}')
    with pytest.raises(AuthError):
        verify_simhours_request(
            authorization_header=f"Bearer {secret}",
            signature_header=f"t={ts},v1={sig}",
            raw_body=b'{"a":2}',
            secret=secret,
            now_ts=ts,
        )


def test_rejects_stale_timestamp():
    secret = "s"
    body = b"{}"
    old_ts = 1_000_000
    sig = compute_signature(secret, old_ts, body)
    with pytest.raises(AuthError):
        verify_simhours_request(
            authorization_header=f"Bearer {secret}",
            signature_header=f"t={old_ts},v1={sig}",
            raw_body=body,
            secret=secret,
            max_age_seconds=300,
            now_ts=old_ts + 301,
        )
