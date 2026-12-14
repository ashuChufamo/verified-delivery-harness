"""Tests for MCP protocol negotiation, WorldClient token isolation, ModelGateway routing, and audit_evidence."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from harness.auth import compute_signature
from harness.budget import BudgetGuard
from harness.config import HarnessConfig
from harness.db import HarnessDB
from harness.gateway import GatewayError, ModelGatewayClient
from harness.ledger import LedgerRecorder
from harness.router import DEFAULT_MODELS, ModelSpec, StageRouter
from harness.server import create_app
from harness.world_client import WorldClient, WorldClientError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from audit_evidence import audit_directory
from run_local_simulation import run_local_simulation


def _cfg(tmp_path: Path, secret: str = "proto-sec") -> HarnessConfig:
    return HarnessConfig(
        repo_root=tmp_path,
        host="127.0.0.1",
        port=8000,
        registration_secret=secret,
        signature_max_age_seconds=300,
        allow_unsigned_local=False,
        harness_name="verified-delivery-harness",
        harness_version="0.1.0",
        harness_repo_url="https://example.com/repo",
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
        git_author_name="bot",
        git_author_email="bot@local",
        default_deliver_timeout_seconds=10.0,
    )


def _signed(secret: str, body: bytes) -> dict[str, str]:
    ts = int(time.time())
    return {
        "Authorization": f"Bearer {secret}",
        "X-SimHours-Signature": f"t={ts},v1={compute_signature(secret, ts, body)}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }


def test_mcp_initialize_tools_list_and_call(tmp_path: Path):
    secret = "proto-sec"
    app = create_app(_cfg(tmp_path, secret))
    with TestClient(app) as client:
        init_body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "simhours-probe", "version": "1.0"},
                },
            }
        ).encode()
        r_init = client.post("/mcp", content=init_body, headers=_signed(secret, init_body))
        assert r_init.status_code == 200
        assert "capabilities" in r_init.json()["result"]

        list_body = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}).encode()
        r_list = client.post("/mcp", content=list_body, headers=_signed(secret, list_body))
        assert r_list.status_code == 200
        names = {t["name"] for t in r_list.json()["result"]["tools"]}
        assert {"describe", "submit_order", "order_status", "deliver"}.issubset(names)


@pytest.mark.anyio
async def test_world_client_token_separation_and_expiry(tmp_path: Path):
    wc = WorldClient(
        mcp_url="https://world.example/mcp",
        factory_token="fac-tok",
        app_token="app-tok",
        conversations_dir=tmp_path,
        product_id="p1",
        run_id="r1",
        expires_at="2020-01-01T00:00:00Z",
    )
    assert wc.is_token_expired() is True
    with pytest.raises(WorldClientError, match="expired"):
        await wc.world_brief()

    wc_live = WorldClient(
        mcp_url="https://world.example/mcp",
        factory_token="fac-tok",
        app_token="app-tok",
        conversations_dir=tmp_path,
        product_id="p1",
        run_id="r1",
    )
    with pytest.raises(WorldClientError, match="Security violation"):
        await wc_live.call_tool("mark_build_complete", {}, use_app_token=True)


@pytest.mark.anyio
async def test_gateway_allowlist_cooldown_and_reserved_change_budget(tmp_path: Path):
    cfg = _cfg(tmp_path)
    db = HarnessDB(cfg.db_path)
    ledger = LedgerRecorder(db, cfg.ledger_dir)
    budget = BudgetGuard(db, default_budget_usd=1.0)
    router = StageRouter(reserved_change_budget_ratio=0.25)
    gw = ModelGatewayClient(cfg, budget, ledger, router, cooldown_seconds=60.0)

    budget.initialize_run("run-gw", 1.0)
    # 25% reserved for change orders -> new_product can only use $0.75 initially
    assert router.available_budget_for_order(total_budget_usd=1.0, spent_usd=0.0, order_kind="new_product") == pytest.approx(0.75)
    assert router.available_budget_for_order(total_budget_usd=1.0, spent_usd=0.75, order_kind="change") == pytest.approx(0.25)

    disallowed = ModelSpec("openai-compatible", "unapproved-model", 3, 1.0, 1.0)
    with pytest.raises(GatewayError, match="model_not_allowlisted"):
        await gw.complete(
            run_id="run-gw",
            order_id="o1",
            product_id="p1",
            stage="implement",
            model=disallowed,
            messages=[{"role": "user", "content": "hi"}],
        )

    gw.trigger_cooldown("openai-compatible")
    with pytest.raises(GatewayError, match="provider_cooldown"):
        await gw.complete(
            run_id="run-gw",
            order_id="o1",
            product_id="p1",
            stage="implement",
            model=DEFAULT_MODELS[1],
            messages=[{"role": "user", "content": "hi"}],
        )


def test_audit_evidence_reconciles_local_simulation(tmp_path: Path):
    report = run_local_simulation(tmp_path)
    assert report["deliveries_served"] == 46
    audit = audit_directory(tmp_path)
    assert audit["ok"] is True, audit["errors"]
    assert audit["deliveries_reconciled"] == 46
    assert audit["ledger_entries"] == 10
    assert audit["releases_verified"] == 2
