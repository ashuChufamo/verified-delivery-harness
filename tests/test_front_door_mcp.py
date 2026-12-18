import json
import subprocess
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from harness.auth import compute_signature
from harness.config import HarnessConfig
from harness.git_ops import GitOpsError
from harness.server import create_app


def _signed_headers(secret: str, body: bytes) -> dict[str, str]:
    ts = int(time.time())
    sig = compute_signature(secret, ts, body)
    return {
        "Authorization": f"Bearer {secret}",
        "X-SimHours-Signature": f"t={ts},v1={sig}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }


def _mcp_call(client: TestClient, secret: str, tool_name: str, arguments: dict, path: str = "/mcp"):
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": arguments},
    }
    raw = json.dumps(payload).encode("utf-8")
    resp = client.post(path, content=raw, headers=_signed_headers(secret, raw))
    assert resp.status_code == 200, resp.text
    data = resp.json()
    text = data["result"]["content"][0]["text"]
    return json.loads(text)


def _make_config(tmp_path: Path, secret: str = "front-door-secret") -> HarnessConfig:
    return HarnessConfig(
        repo_root=tmp_path,
        host="127.0.0.1",
        port=8000,
        registration_secret=secret,
        signature_max_age_seconds=300,
        allow_unsigned_local=False,
        harness_name="verified-delivery-harness",
        harness_version="0.1.0",
        harness_repo_url="https://github.com/ashuChufamo/verified-delivery-harness",
        workdir=tmp_path / "workdir",
        examiner_dir=tmp_path / "examiner_vault",
        db_path=tmp_path / "workdir" / "harness.db",
        ledger_dir=tmp_path / "ledger",
        conversations_dir=tmp_path / "conversations",
        deliveries_dir=tmp_path / "deliveries",
        git_remote="",
        model_openai_base_url="",
        model_anthropic_base_url="",
        model_api_key="",
        budget_usd=5.0,
        github_token="",
        github_owner="",
        git_author_name="verified-delivery-bot",
        git_author_email="bot@verified-delivery.local",
        default_deliver_timeout_seconds=10.0,
    )


def test_front_door_end_to_end_and_blue_green(tmp_path: Path):
    secret = "front-door-secret"
    cfg = _make_config(tmp_path, secret=secret)
    app = create_app(cfg)

    with TestClient(app) as client:
        # Unauthenticated MCP call must return 401
        unauth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert unauth.status_code == 401

        # Health endpoint works unauthenticated
        assert client.get("/healthz").status_code == 200

        # MCP initialize + tools/list handshake
        init_payload = {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "simhours-contract-test", "version": "1.0"},
            },
        }
        init_raw = json.dumps(init_payload).encode("utf-8")
        init_resp = client.post("/mcp", content=init_raw, headers=_signed_headers(secret, init_raw))
        assert init_resp.status_code == 200, init_resp.text
        assert "serverInfo" in init_resp.json()["result"]

        tools_payload = {"jsonrpc": "2.0", "id": 100, "method": "tools/list", "params": {}}
        tools_raw = json.dumps(tools_payload).encode("utf-8")
        tools_resp = client.post("/mcp", content=tools_raw, headers=_signed_headers(secret, tools_raw))
        assert tools_resp.status_code == 200, tools_resp.text
        tool_names = {t["name"] for t in tools_resp.json()["result"]["tools"]}
        assert {"describe", "submit_order", "order_status", "deliver"} <= tool_names

        # describe via /mcp and /
        desc = _mcp_call(client, secret, "describe", {}, path="/mcp")
        assert desc["contract_version"] == "1"
        assert "python-verified-harness" in desc["harnesses"]
        desc_root = _mcp_call(client, secret, "describe", {}, path="/")
        assert desc_root["contract_version"] == "1"

        # submit_order (new_product)
        order_args = {
            "order_id": "ord-ht-1",
            "run_id": "run-ht-1",
            "kind": "new_product",
            "client_name": "Halden Trail",
            "request_text": "Handle returns and refunds",
            "world": {},
            "virtual_now": "2026-12-14T10:00:00Z",
        }
        sub1 = _mcp_call(client, secret, "submit_order", order_args)
        sub2 = _mcp_call(client, secret, "submit_order", order_args)
        assert sub1 == sub2
        assert sub1["accepted"] is True
        assert sub1["product_id"] == sub2["product_id"] == "halden-trail"

        # Wait briefly for background task to complete
        status = None
        for _ in range(400):
            status = _mcp_call(client, secret, "order_status", {"order_id": "ord-ht-1"})
            if status["state"] in {"live", "failed"}:
                break
            time.sleep(0.05)
        assert status is not None
        assert status["state"] == "live", status
        assert status["release"] == "v1"
        v1_sha = app.state.db.get_live_release("halden-trail")["commit_sha"]

        # Verify commit exists in product repo and bare remote
        bare_repo = cfg.workdir / "remotes" / "halden-trail.git"
        rev = subprocess.run(
            ["git", "--git-dir", str(bare_repo), "rev-parse", "main"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert rev.stdout.strip() == v1_sha

        # deliver on v1 + repeat request_id idempotency
        d1 = _mcp_call(
            client,
            secret,
            "deliver",
            {
                "product_id": "halden-trail",
                "request_id": "req-100",
                "kind": "ticket.created",
                "virtual_now": "2026-12-14T10:05:00Z",
                "payload": {"ticket_id": "T-100"},
            },
        )
        d1_dup = _mcp_call(
            client,
            secret,
            "deliver",
            {
                "product_id": "halden-trail",
                "request_id": "req-100",
                "kind": "ticket.created",
                "virtual_now": "2026-12-14T10:05:00Z",
                "payload": {"ticket_id": "T-100"},
            },
        )
        assert d1 == d1_dup
        assert d1["served_by_version"] == "v1"
        assert d1["status"] == "handled"

        # change order deploys v2 cleanly
        chg_args = {
            "order_id": "ord-ht-2",
            "run_id": "run-ht-1",
            "kind": "change",
            "product_id": "halden-trail",
            "client_name": "Halden Trail",
            "request_text": "Holiday policy update: Orders delivered Nov 15 to Dec 31 get 45 days for a full refund. Store credit for late returns gets a 10% bonus after the label fee. Approval limit drops to $150.",
            "world": {},
            "virtual_now": "2026-12-14T12:00:00Z",
        }
        _mcp_call(client, secret, "submit_order", chg_args)
        for _ in range(400):
            st2 = _mcp_call(client, secret, "order_status", {"order_id": "ord-ht-2"})
            if st2["state"] in {"live", "failed"}:
                break
            time.sleep(0.05)
        assert st2["state"] == "live", st2
        assert st2["release"] == "v2"

        # Old ticket T-100 stays pinned to v1; new ticket T-200 goes to v2
        d_old = _mcp_call(
            client,
            secret,
            "deliver",
            {
                "product_id": "halden-trail",
                "request_id": "req-101",
                "kind": "approval.decided",
                "virtual_now": "2026-12-14T12:05:00Z",
                "payload": {"ticket_id": "T-100", "event_id": "evt-1"},
            },
        )
        d_new = _mcp_call(
            client,
            secret,
            "deliver",
            {
                "product_id": "halden-trail",
                "request_id": "req-200",
                "kind": "ticket.created",
                "virtual_now": "2026-12-14T12:06:00Z",
                "payload": {"ticket_id": "T-200"},
            },
        )
        assert d_old["served_by_version"] == "v1"
        assert d_new["served_by_version"] == "v2"

        # Verify ledger & RELEASES.md recorded
        ledger_file = cfg.ledger_dir / "halden-trail.jsonl"
        assert ledger_file.exists()
        assert (cfg.repo_root / "RELEASES.md").exists()


def test_friday_commit_gate_blocks_before_launch(tmp_path: Path):
    from datetime import datetime, timezone
    from harness.git_ops import HarnessGitManager

    cfg = _make_config(tmp_path)
    gm = HarnessGitManager(cfg)
    with pytest.raises(GitOpsError, match="Blocked Friday product commit"):
        gm.check_friday_timestamp_gate(
            "Friday Client",
            is_friday_scenario=True,
            now_utc=datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc),
        )
    # After 2026-12-18 06:00 UTC the gate must allow Friday commits.
    gm.check_friday_timestamp_gate(
        "Friday Client",
        is_friday_scenario=True,
        now_utc=datetime(2026, 12, 18, 6, 0, 0, tzinfo=timezone.utc),
    )
