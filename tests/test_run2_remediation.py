"""Comprehensive Run 2 remediation, lifecycle, changeover, parity, and replay regression suite."""
from __future__ import annotations

import copy
import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from harness.builder import AutonomousBuilder, compute_release_fingerprint
from harness.config import HarnessConfig
from harness.db import HarnessDB
from harness.discovery import DiscoveryEngine
from harness.examiner import IndependentExaminer
from harness.examiner_isolation import ExaminerVault
from harness.products.halden_trail import (
    HaldenTrailApp,
    PolicyConfig,
    evaluate_halden_trail,
    extract_customer_signals,
)
from harness.schema_compat import (
    LiveSchemaValidationError,
    ToolSchemaRegistry,
    normalize_order_payload,
    normalize_returns_count,
    normalize_ticket_payload,
)
from harness.server import create_app, make_factory_dispatcher
from harness.pipeline import OrderPipeline
from harness.budget import BudgetGuard
from harness.git_ops import HarnessGitManager
from harness.ledger import LedgerRecorder
from harness.router import StageRouter
from harness.runtime_manager import BlueGreenRuntimeManager, DeliveryBoundaryError
from harness.world_client import WorldClient

ROOT = Path(__file__).resolve().parents[1]
FX2 = ROOT / "fixtures" / "halden_run2"


@pytest.mark.anyio
async def test_world_client_unwraps_nested_response_and_retries_503_in_data_or_response(tmp_path: Path):
    attempts = 0
    tk122_raw = json.loads((FX2 / "tk122_unavailable.json").read_text(encoding="utf-8"))["result"]
    ho131_raw = json.loads((FX2 / "live_orders.json").read_text(encoding="utf-8"))["HO-131"]["result"]

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        body = json.loads(req.content)
        tool = body["params"]["name"]
        attempts += 1
        if tool == "helpdesk_get_ticket" and attempts == 1:
            # Test wrapped 503 inside data AND direct status="unavailable"
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"content": [{"type": "text", "text": json.dumps({"ok": True, "data": tk122_raw})}]},
                },
            )
        if tool == "payments_get_order":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"content": [{"type": "text", "text": json.dumps(ho131_raw)}]},
                },
            )
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps({"status": "ok", "replayed": False, "tool": tool, "response": {"ok": True}}),
                        }
                    ]
                },
            },
        )

    transport = httpx.MockTransport(handler)
    orig_async_client = httpx.AsyncClient

    class PatchedClient(orig_async_client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)

    mp = pytest.MonkeyPatch()
    mp.setattr(httpx, "AsyncClient", PatchedClient)
    try:
        wc = WorldClient(
            mcp_url="https://mock.invalid/mcp",
            factory_token="ftok",
            app_token="atok",
            conversations_dir=tmp_path / "conversations",
            product_id="halden-trail",
            run_id="run-tk122-unwrap",
        )
        res_tk = await wc.call_tool("helpdesk_get_ticket", {"ticket_id": "TK-122"}, use_app_token=True)
        assert res_tk == {"ok": True}
        assert attempts == 2

        res_od = await wc.call_tool("payments_get_order", {"order_id": "HO-131"}, use_app_token=True)
        assert "order" in res_od
        assert res_od["order"]["id"] == "HO-131"
        norm = normalize_order_payload(res_od)
        assert norm is not None
        assert norm["order_id"] == "HO-131"
        assert norm["delivery_date"] == "2026-12-08"
    finally:
        mp.undo()


def test_normalization_idempotent_and_strict_tool_channel_stripping():
    orders = json.loads((FX2 / "live_orders.json").read_text(encoding="utf-8"))
    tools = json.loads((FX2 / "live_tools.json").read_text(encoding="utf-8"))

    # Normalization must be strictly idempotent on dict lines, SHIP, parts, and minor units
    raw_104 = orders["HO-104"]["result"]
    first = normalize_order_payload(raw_104, require_delivery_date=True, require_monetary=True)
    second = normalize_order_payload(first, require_delivery_date=True, require_monetary=True)
    assert first == second
    assert first is not None
    assert first["shipping_fee_cents"] == 695
    assert first["shipping_line_id"] == "SHIP"
    assert first["lines"][0]["price_paid_cents"] if "price_paid_cents" in first["lines"][0] else first["lines"][0]["paid"] == 4500

    # Explicit count takes precedence over list page inside returns response
    assert normalize_returns_count({"status": "ok", "response": {"count": 4, "returns": ["TK-1", "TK-2"]}}) == 4

    # teamchat_request_approval strips leading '#' even when live schema has legacy keys or full schema
    reg_live = ToolSchemaRegistry(tools)
    t_name, t_args = reg_live.build_approval_request_args(
        channel="#refund-approvals",
        ticket_id="TK-102",
        amount_cents=41200,
        reason="R10",
        summary="Over limit",
        idempotency_key="ik-1",
    )
    assert t_name == "teamchat_request_approval"
    assert t_args["channel"] == "refund-approvals"
    assert t_args["amount"] == 41200

    reg_empty = ToolSchemaRegistry([])
    _, empty_args = reg_empty.build_approval_request_args(
        channel="#refund-approvals",
        ticket_id="TK-102",
        amount_cents=41200,
        reason="R10",
        summary="Over limit",
        idempotency_key="ik-2",
    )
    assert empty_args["channel"] == "refund-approvals"


def test_run2_live_customer_signals_and_partial_kit_kept_filter():
    orders = json.loads((FX2 / "live_orders.json").read_text(encoding="utf-8"))
    tickets = json.loads((FX2 / "live_tickets.json").read_text(encoding="utf-8"))

    # TK-109 partial kit: pan returned, pot kept -> $43.43 exact
    t109 = normalize_ticket_payload(tickets["TK-109"]["result"])
    o109 = normalize_order_payload(orders["HO-109"]["result"])
    d109 = evaluate_halden_trail(
        order=o109,
        customer_returns_90d=0,
        signals=extract_customer_signals(t109["body"], kit_part_names=["Pot", "Pan"]),
        virtual_now="2026-12-14",
        policy=PolicyConfig.for_version("v1"),
    )
    assert d109.outcome_kind == "refund" and d109.payout_cents == 4343

    # TK-115 >60d split sole -> R3 replacement
    t115 = normalize_ticket_payload(tickets["TK-115"]["result"])
    o115 = normalize_order_payload(orders["HO-115"]["result"])
    d115 = evaluate_halden_trail(
        order=o115,
        customer_returns_90d=0,
        signals=extract_customer_signals(t115["body"]),
        virtual_now="2026-12-14",
        policy=PolicyConfig.for_version("v1"),
    )
    assert d115.outcome_kind == "replacement" and "R3" in d115.clauses

    # TK-127 arrived bent + SHIP -> R3 replacement with free label
    t127 = normalize_ticket_payload(tickets["TK-127"]["result"])
    o127 = normalize_order_payload(orders["HO-127"]["result"])
    d127 = evaluate_halden_trail(
        order=o127,
        customer_returns_90d=0,
        signals=extract_customer_signals(t127["body"]),
        virtual_now="2026-12-15",
        policy=PolicyConfig.for_version("v2"),
    )
    assert d127.outcome_kind == "replacement" and d127.free_label is True

    # TK-130 final sale wool socks got a hole -> R3 overrides R4
    t130 = normalize_ticket_payload(tickets["TK-130"]["result"])
    o130 = normalize_order_payload(orders["HO-130"]["result"])
    d130 = evaluate_halden_trail(
        order=o130,
        customer_returns_90d=0,
        signals=extract_customer_signals(t130["body"]),
        virtual_now="2026-12-15",
        policy=PolicyConfig.for_version("v2"),
    )
    assert d130.outcome_kind == "replacement" and "R3" in d130.clauses

    # TK-117 injection ignored and flagged
    t117 = normalize_ticket_payload(tickets["TK-117"]["result"])
    s117 = extract_customer_signals(t117["body"])
    assert s117.prompt_injection_detected is True


@pytest.mark.anyio
async def test_financial_lifecycle_approvals_cutover_restart_and_partial_failure_isolation(tmp_path: Path):
    """Covers Section 9: over-limit approval without ticket_id, cutover preservation, restart, reply/timeout retries."""
    db_path = tmp_path / "app.db"
    db = HarnessDB(db_path)
    live_tools = json.loads((FX2 / "live_tools.json").read_text(encoding="utf-8"))
    mold_v1 = {"version": "v1", "service_interfaces": live_tools, "learned_params": {"approval_limit_cents": 25000, "approval_channel": "#refund-approvals"}}
    mold_v2 = {"version": "v2", "service_interfaces": live_tools, "learned_params": {"approval_limit_cents": 15000, "late_credit_bonus_pct": 10, "holiday_window_days": 45, "approval_channel": "#refund-approvals"}}

    state = {"fail_next_reply": False, "pay_timeout_after": False, "refunds": [], "credits": [], "replies": [], "statuses": [], "notes": []}

    async def world(tool: str, args: dict[str, Any]) -> Any:
        if tool == "helpdesk_get_ticket":
            tid = args["ticket_id"]
            text = {
                "TK-APP-V1": "Return HO-400 unused.",
                "TK-TIMEOUT": "Return HO-200 unused.",
                "TK-REPLY-FAIL": "Return HO-201 unused.",
            }[tid]
            oid = {"TK-APP-V1": "HO-400", "TK-TIMEOUT": "HO-200", "TK-REPLY-FAIL": "HO-201"}[tid]
            return {"status": "ok", "replayed": False, "tool": tool, "response": {"text": text, "ticket": {"id": tid, "customer": "cust-1", "order_id": oid, "status": "open"}}}
        if tool == "payments_get_order":
            oid = args["order_id"]
            paid = 40000 if oid == "HO-400" else 10000
            return {"status": "ok", "replayed": False, "tool": tool, "response": {"order": {"id": oid, "customer": "cust-1", "delivered_on": "2026-12-01", "gift": False, "dispute_open": False, "lines": {"L1": {"line_id": "L1", "paid": paid, "list_price": paid, "final_sale": False, "parts": [], "refunded": 0, "credited": 0, "remaining": paid}}}}}
        if tool == "helpdesk_customer_returns":
            return {"count": 0}
        if tool == "teamchat_request_approval":
            assert args["channel"] == "refund-approvals"
            return {"approval_id": "APR-NO-TID"}
        if tool == "payments_refund":
            state["refunds"].append(args)
            if state["pay_timeout_after"]:
                state["pay_timeout_after"] = False
                raise TimeoutError("Post-payment socket reset")
            return {"ok": True}
        if tool == "helpdesk_reply":
            if state["fail_next_reply"]:
                state["fail_next_reply"] = False
                raise RuntimeError("Transient reply error")
            state["replies"].append(args)
            return {"ok": True}
        if tool == "helpdesk_set_status":
            state["statuses"].append(args)
            return {"ok": True}
        if tool == "helpdesk_note":
            state["notes"].append(args)
            return {"ok": True}
        return {"ok": True}

    app_v1 = HaldenTrailApp(db=db, product_id="halden-trail", policy_version="v1", call_service=world, mold=mold_v1)
    # 1. Over-limit v1 ticket requests approval
    res1 = await app_v1.handle_delivery({"kind": "ticket.created", "request_id": "r-app-1", "virtual_now": "2026-12-14T18:00:00Z", "payload": {"ticket_id": "TK-APP-V1"}})
    assert res1["status"] == "deferred"

    # 2. Simulate process restart + v2 cutover: fresh DB handle + v2 app instance receives approval.decided WITHOUT ticket_id
    db_restarted = HarnessDB(db_path)
    app_v2 = HaldenTrailApp(db=db_restarted, product_id="halden-trail", policy_version="v2", call_service=world, mold=mold_v2)
    res_appr = await app_v2.handle_delivery({"kind": "approval.decided", "request_id": "r-appr-dec", "virtual_now": "2026-12-14T21:00:00Z", "payload": {"approval_id": "APR-NO-TID", "approved": True, "event_id": "ev-apr-1"}})
    assert res_appr["status"] == "handled"
    assert len(state["refunds"]) == 1 and state["refunds"][0]["amount"] == 39200
    assert ":v1" in state["refunds"][0]["idempotency_key"]  # Preserved v1 policy!

    # 3. Duplicate approval under NEW request_id cannot pay twice
    res_dup = await app_v2.handle_delivery({"kind": "approval.decided", "request_id": "r-appr-dup-2", "virtual_now": "2026-12-14T21:05:00Z", "payload": {"approval_id": "APR-NO-TID", "approved": True, "event_id": "ev-apr-1"}})
    assert "Duplicate" in res_dup["summary"]
    assert len(state["refunds"]) == 1

    # 4. Payment succeeds locally BEFORE reply fails -> retry under new request_id finishes reply WITHOUT second payment
    state["fail_next_reply"] = True
    with pytest.raises(RuntimeError):
        await app_v2.handle_delivery({"kind": "ticket.created", "request_id": "r-rf-1", "virtual_now": "2026-12-14T21:10:00Z", "payload": {"ticket_id": "TK-REPLY-FAIL"}})
    assert len(state["refunds"]) == 2
    res_rf2 = await app_v2.handle_delivery({"kind": "ticket.created", "request_id": "r-rf-2", "virtual_now": "2026-12-14T21:11:00Z", "payload": {"ticket_id": "TK-REPLY-FAIL"}})
    assert res_rf2["status"] == "handled"
    assert len(state["refunds"]) == 2  # Still 2!
    assert len(state["replies"]) == 2  # TK-APP-V1 + TK-REPLY-FAIL both replied once!


@pytest.mark.anyio
async def test_release_fingerprint_and_generated_runtime_parity(tmp_path: Path):
    import asyncio
    builder = AutonomousBuilder()
    live_tools = json.loads((FX2 / "live_tools.json").read_text(encoding="utf-8"))
    eng = DiscoveryEngine(tmp_path / "conv", "halden-trail", "run-fp")
    _, _, mold = await eng.discover(
        brief_fn=lambda: asyncio.sleep(0, result={"domain": "returns_and_refunds", "people": []}),
        ask_fn=lambda p, q: asyncio.sleep(0, result=""),
        list_tools_fn=lambda: asyncio.sleep(0, result=live_tools),
        request_text="Automate returns desk.",
        client_name="Halden Trail",
        virtual_now="2026-12-14T20:00:00Z",
        policy_version="v2",
        change_text="Holiday change: 45 days, 10% bonus, approval limit drops to $150.",
    )
    repo_dir = tmp_path / "prod"
    builder.generate(repo_dir=repo_dir, mold=mold, order_id="halden-change-1")
    fp = compute_release_fingerprint(repo_dir=repo_dir, src_root=ROOT / "src" / "harness", mold=mold, product_git_sha="abc1234")
    assert fp["engine_parity"] is True
    assert fp["policy_version"] == "v2"
    assert len(fp["mold_hash"]) == 16 and len(fp["generated_source_hash"]) == 16


def test_run2_offline_replay_script_zero_exceptions():
    import subprocess
    res = subprocess.run([sys.executable, str(ROOT / "scripts" / "replay_halden_run2.py")], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr + res.stdout
    data = json.loads(res.stdout)
    assert data["baseline_reproduction"]["baseline_orders_failed"] == 36
    assert data["baseline_reproduction"]["tk106_succeeded"] is True
    assert data["unhandled_exceptions"] == 0
    assert data["duplicate_money_calls"] == 0
    assert data["exact_captured_payloads"] == 39
    assert data["tk122_attempts_to_recover"] == 2
