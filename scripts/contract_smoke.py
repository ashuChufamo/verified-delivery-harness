"""Signed Factory contract v1 smoke script for local or ngrok URL."""
from __future__ import annotations

import argparse
import json
import os
import time

import httpx

from harness.auth import compute_signature, compute_standard_webhook_signature


def call_tool(base_url: str, secret: str, name: str, arguments: dict) -> dict:
    payload = {
        "jsonrpc": "2.0",
        "id": int(time.time() * 1000) % 100000,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    raw = json.dumps(payload).encode("utf-8")
    ts = int(time.time())
    if secret.startswith("whsec_"):
        wh_id = f"smoke-{ts}"
        headers = {
            "webhook-id": wh_id,
            "webhook-timestamp": str(ts),
            "webhook-signature": compute_standard_webhook_signature(secret, wh_id, ts, raw),
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
    else:
        sig = compute_signature(secret, ts, raw)
        headers = {
            "Authorization": f"Bearer {secret}",
            "X-SimHours-Signature": f"t={ts},v1={sig}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
    url = base_url.rstrip("/") + "/mcp"
    resp = httpx.post(url, content=raw, headers=headers, timeout=15.0)
    resp.raise_for_status()
    return resp.json()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--secret", default=os.getenv("SIMHOURS_REGISTRATION_SECRET", ""))
    args = parser.parse_args()

    health = httpx.get(args.url.rstrip("/") + "/healthz", timeout=10.0)
    print("healthz:", health.status_code, health.json())
    if not args.secret:
        print("SIMHOURS_REGISTRATION_SECRET not set; skipping signed MCP describe check.")
        return 0
    desc = call_tool(args.url, args.secret, "describe", {})
    print("describe:", json.dumps(desc, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
