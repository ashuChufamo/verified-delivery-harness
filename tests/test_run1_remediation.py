"""Comprehensive regression tests for Halden Trail Run 1 remediation (P0 & P1)."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from harness.builder import AutonomousBuilder
from harness.db import HarnessDB
from harness.discovery import DiscoveryEngine
from harness.examiner import IndependentExaminer
from harness.examiner_isolation import ExaminerVault
from harness.products.halden_trail import HaldenTrailApp, PolicyConfig, evaluate_halden_trail, extract_customer_signals
from harness.runtime_manager import BlueGreenRuntimeManager, DeliveryBoundaryError
from harness.schema_compat import (
    LiveSchemaValidationError,
    ToolSchemaRegistry,
    normalize_order_payload,
    normalize_ticket_payload,
    normalize_webhook_event,
)
from harness.world_client import NonRetryableWorldError, WorldClient, WorldClientError
from replay_halden_run1 import run_offline_replay

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures" / "halden_run1"


def test_live_schema_normalization_and_validation():
    ho131 = json.loads((FIXTURES / "payments_get_order_HO-131.json").read_text())["result"]
    norm = normalize_order_payload(ho131, require_delivery_date=True, require_monetary=True)
    assert norm is not None
    assert norm["order_id"] == "HO-131"
    assert norm["delivery_date"] == "2026-12-08"
    assert norm["open_dispute"] is False
    assert norm["customer"] == "cust-131"
    assert len(norm["lines"]) == 1
    assert norm["lines"][0]["line_id"] == "L1"
    assert norm["lines"][0]["paid"] == 2400

    # Preserves dictionary keys when inner line omits line_id and extracts SHIP
    with_ship = {
        "order": {
            "id": "HO-SHIP",
            "delivered_on": "2026-12-09",
            "dispute_open": True,
            "lines": {
                "LINE_A": {"paid": 5000, "refunded": 1000, "remaining": 4000, "parts": [{"name": "lid", "list_price": 1000}]},
                "SHIP": {"sku": "SHIP", "paid": 895},
            },
        }
    }
    norm_ship = normalize_order_payload(with_ship, require_delivery_date=True, require_monetary=True)
    assert norm_ship["open_dispute"] is True
    assert norm_ship["shipping_fee_cents"] == 895
    assert norm_ship["shipping_line_id"] == "SHIP"
    assert norm_ship["lines"][0]["line_id"] == "LINE_A"
    assert norm_ship["lines"][0]["kit_parts"][0]["name"] == "lid"

    # Never invents missing delivery date or missing financial values
    with pytest.raises(LiveSchemaValidationError):
        normalize_order_payload({"order": {"id": "HO-BAD", "lines": {"L1": {"paid": 1000}}}}, require_delivery_date=True)
    with pytest.raises(LiveSchemaValidationError):
        normalize_order_payload({"order": {"id": "HO-BAD2", "delivered_on": "2026-12-08", "lines": {"L1": {"paid": -5}}}}, require_monetary=True)

    # Ticket preserves top-level customer text over empty nested ticket.text
    t = normalize_ticket_payload(
        {"text": "Top level customer complaint", "ticket": {"id": "TK-X", "text": "", "customer": "c-9", "merged_into": "TK-1"}}
    )
    assert t["ticket_id"] == "TK-X"
    assert t["body"] == "Top level customer complaint"
    assert t["merged_into"] == "TK-1"


def test_dynamic_tool_argument_mapping_and_outbound_validation():
    ifaces = json.loads((FIXTURES / "service_interfaces.json").read_text())["service_interfaces"]
    reg = ToolSchemaRegistry(ifaces)

    # Selects exposed payments_refund / payments_credit (NOT unexposed *_line)
    calls = reg.build_payout_calls(
        outcome_kind="store_credit",
        order_id="HO-1",
        customer="cust-1",
        line_ids=["L1"],
        payout_cents=3000,
        shipping_refund_cents=500,
        shipping_line_id="SHIP",
        reason="Halden R8 credit",
        idempotency_key="pay-1",
    )
    assert len(calls) == 2
    assert calls[0][0] == "payments_credit"
    assert calls[0][1]["amount"] == 2500
    assert calls[0][1]["customer"] == "cust-1"
    assert calls[0][1]["line_id"] == "L1"
    assert calls[1][1]["line_id"] == "SHIP"
    assert calls[1][1]["amount"] == 500
    assert calls[1][1]["idempotency_key"] == "pay-1:ship"

    # Unexposed tool name raises validation error when full live catalog is loaded
    with pytest.raises(LiveSchemaValidationError):
        reg.select_tool("nonexistent_payment_tool")

    # Missing required line_id on payments_label fails pre-flight validation
    with pytest.raises(LiveSchemaValidationError):
        reg.build_label_args(order_id="HO-1", free=False, line_id="", idempotency_key="lbl-1")

    # Non-integer cent amount violates payments_refund schema
    with pytest.raises(LiveSchemaValidationError):
        reg.validate_and_prepare(
            "payments_refund",
            {"order_id": "HO-1", "line_id": "L1", "amount": 12.5, "reason": "r", "idempotency_key": "k"},
        )


@pytest.mark.anyio
async def test_tk122_503_retry_classification_and_permanent_errors(tmp_path: Path):
    tk122_err = json.loads((FIXTURES / "tk122_503_error.json").read_text())["result"]
    attempts: dict[str, int] = {"get": 0, "refund": 0, "perm": 0}
    seen_refund_keys: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        name = body["params"]["name"]
        args = body["params"]["arguments"]
        if name == "helpdesk_get_ticket":
            attempts["get"] += 1
            if attempts["get"] == 1:
                # Exact Run 1 seq=213 envelope (HTTP 200, NO "data" key!)
                return httpx.Response(200, json={"result": {"content": [{"type": "text", "text": json.dumps(tk122_err)}]}})
            return httpx.Response(200, json={"result": {"content": [{"type": "text", "text": json.dumps({"ok": True, "data": {"ticket_id": "TK-122", "text": "Late boots", "order_id": "HO-122"}})}]}})
        if name == "payments_refund":
            attempts["refund"] += 1
            seen_refund_keys.append(args["idempotency_key"])
            if attempts["refund"] == 1:
                return httpx.Response(503, text="upstream unavailable")
            if attempts["refund"] == 2:
                return httpx.Response(200, json={"error": {"code": -32001, "message": "503 timeout"}})
            return httpx.Response(200, json={"result": {"content": [{"type": "text", "text": json.dumps({"ok": True, "data": {"refund_id": "ref-1"}})}]}})
        if name == "payments_exchange":
            attempts["perm"] += 1
            return httpx.Response(200, json={"result": {"content": [{"type": "text", "text": json.dumps({"ok": False, "error": "out_of_stock"})}]}})
        return httpx.Response(200, json={"result": {"content": [{"type": "text", "text": "{}"}]}})

    wc = WorldClient(
        mcp_url="https://mock.simhours.local/api/mcp",
        factory_token="ftok",
        app_token="atok",
        conversations_dir=tmp_path / "conv",
        product_id="halden-trail",
        run_id="run-tk122",
    )
    orig_client = httpx.AsyncClient

    class MockAsyncClient(httpx.AsyncClient):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    # Monkey-patch via module import temporarily
    import harness.world_client as wc_mod
    wc_mod.httpx.AsyncClient = MockAsyncClient  # type: ignore[misc]
    try:
        t = await wc.call_tool("helpdesk_get_ticket", {"ticket_id": "TK-122"}, use_app_token=True)
        assert attempts["get"] == 2
        assert t["ticket_id"] == "TK-122"

        ref = await wc.call_tool("payments_refund", {"order_id": "HO-122", "idempotency_key": "pay:TK-122:v2"}, use_app_token=True)
        assert ref["refund_id"] == "ref-1"
        assert attempts["refund"] == 3
        assert seen_refund_keys == ["pay:TK-122:v2", "pay:TK-122:v2", "pay:TK-122:v2"]

        with pytest.raises(NonRetryableWorldError):
            await wc.call_tool("payments_exchange", {"order_id": "HO-122", "line_id": "L1", "sku": "S1", "idempotency_key": "ex-1"}, use_app_token=True)
        assert attempts["perm"] == 1  # Zero retries on permanent out_of_stock error
    finally:
        wc_mod.httpx.AsyncClient = orig_client  # type: ignore[misc]


@pytest.mark.anyio
async def test_delivery_exception_boundary_and_retry_isolation(tmp_path: Path):
    db = HarnessDB(tmp_path / "boundary.db")
    mgr = BlueGreenRuntimeManager(db, tmp_path / "deliveries")
    calls = {"fail": True}

    async def flaky_handler(ctx: dict[str, Any]) -> dict[str, Any]:
        if calls["fail"]:
            raise WorldClientError("Transient 503", tool_name="helpdesk_get_ticket", retry_count=3, retryable=True)
        return {"status": "handled", "summary": "recovered ok"}

    await mgr.deploy_candidate(
        product_id="halden-trail",
        version="v1",
        commit_sha="abc1234",
        repo_url="local",
        mold={"product_id": "halden-trail", "version": "v1"},
        handler=flaky_handler,
    )

    with pytest.raises(DeliveryBoundaryError) as ei:
        await mgr.dispatch_delivery(
            product_id="halden-trail",
            request_id="req-fail-1",
            kind="ticket.created",
            virtual_now="2026-12-14T10:00:00Z",
            payload={"ticket_id": "TK-ERR"},
            run_id="run-err",
        )
    rec = ei.value.record
    assert rec["failure_category"] == "transient_world_error"
    assert rec["tool_name"] == "helpdesk_get_ticket"
    assert rec["retry_count"] == 3
    assert rec["disposition"] == "failed_retryable"
    # Critical invariant: transient failure NOT cached as completed delivery!
    assert db.get_delivery("req-fail-1") is None
    assert len(db.list_delivery_failures("req-fail-1")) == 1

    # Retry succeeds once world recovers
    calls["fail"] = False
    ok = await mgr.dispatch_delivery(
        product_id="halden-trail",
        request_id="req-fail-1",
        kind="ticket.created",
        virtual_now="2026-12-14T10:01:00Z",
        payload={"ticket_id": "TK-ERR"},
        run_id="run-err",
    )
    assert ok["status"] == "handled"
    assert db.get_delivery("req-fail-1") is not None


@pytest.mark.anyio
async def test_merged_ticket_skips_reply_without_error(tmp_path: Path):
    db = HarnessDB(tmp_path / "merged.db")
    ifaces = json.loads((FIXTURES / "service_interfaces.json").read_text())["service_interfaces"]
    called: list[str] = []

    async def world(tool: str, args: dict[str, Any]) -> Any:
        called.append(tool)
        if tool == "helpdesk_get_ticket":
            return {"ticket_id": "TK-M", "merged_into": "TK-101", "text": "Dup", "status": "open"}
        return {"ok": True}

    app = HaldenTrailApp(
        db=db,
        product_id="halden-trail",
        policy_version="v1",
        call_service=world,
        mold={"version": "v1", "service_interfaces": ifaces},
    )
    res = await app.handle_delivery({"kind": "ticket.created", "request_id": "req-m", "virtual_now": "2026-12-14", "payload": {"ticket_id": "TK-M"}})
    assert res["status"] == "handled"
    assert "helpdesk_reply" not in called
    assert "helpdesk_note" in called


@pytest.mark.anyio
async def test_expanded_discovery_reads_policy_pages_and_reply_signature(tmp_path: Path):
    eng = DiscoveryEngine(tmp_path / "conv", "halden-trail", "run-disc")
    asked: list[str] = []
    policy_reads: list[str] = []

    async def _brief():
        return {
            "domain": "returns_and_refunds",
            "people": [
                {"person_id": "rosa", "role": "head-of-customer-operations"},
                {"person_id": "tomas", "role": "finance-lead"},
                {"person_id": "ivy", "role": "support-team-lead"},
                {"person_id": "sam", "role": "it-engineer"},
            ],
        }

    async def _ask(pid: str, q: str):
        asked.append(q)
        if pid == "ivy":
            return {"persona_id": "ivy", "reply": 'R1 30 days. Replies are plain and short and sign "Halden Trail Support".'}
        if pid == "tomas":
            return {"persona_id": "tomas", "reply": "R10 above $250 waits in #refund-approvals. $8 label fee."}
        return {"persona_id": pid, "reply": "Confirmed; test mode only with 503 retry."}

    async def _list_tools():
        return [{"name": "policy_list"}, {"name": "policy_read"}, {"name": "payments_refund"}]

    async def _call_tool(tool: str, args: dict[str, Any]):
        if tool == "policy_list":
            return {"pages": [{"page_id": "public-returns", "title": "Public Returns"}]}
        if tool == "policy_read":
            policy_reads.append(args["page_id"])
            return {"page_id": args["page_id"], "body": "30 day returns"}
        return {}

    _, transcript, mold = await eng.discover(
        brief_fn=_brief,
        ask_fn=_ask,
        list_tools_fn=_list_tools,
        call_tool_fn=_call_tool,
        request_text="Returns desk",
        client_name="Halden Trail",
        virtual_now="2026-12-13T23:00:00Z",
        policy_version="v1",
    )
    assert 20 <= len(transcript) <= 60
    assert policy_reads == ["public-returns"]
    assert mold.learned_params["reply_signature"] == "Halden Trail Support"


@pytest.mark.anyio
async def test_offline_run1_replay_passes_with_zero_errors():
    summary = await run_offline_replay()
    assert summary["captured_run1_dispatches"] == 47
    assert summary["synthetic_continuations"] == 3
    assert summary["total_replayed_rows"] == 50
    assert summary["unhandled_exceptions"] == 0
    assert summary["duplicate_money_calls"] == 0
    assert summary["duplicate_retry_check"] == "handled"
    # Verify signal extraction handles Halden HO- prefix
    sig = extract_customer_signals("Returning item from order HO-131.")
    assert sig.mentioned_order_id == "HO-131"
    # Verify live-schema webhook normalization supports both live & test shapes
    wh = normalize_webhook_event({"type": "refund.settled", "data": {"refund_id": "r1", "order_id": "HO-1", "amount": 2400}})
    assert wh["refund_id"] == "r1" and wh["amount_cents"] == 2400


@pytest.mark.anyio
async def test_examiner_detects_live_schema_bug_and_blocks_mutant(tmp_path: Path):
    ho131 = json.loads((FIXTURES / "payments_get_order_HO-131.json").read_text())["result"]
    builder = AutonomousBuilder()
    eng = DiscoveryEngine(tmp_path / "conv", "halden-trail", "run-gate")
    _, _, mold = await eng.discover(
        brief_fn=lambda: asyncio.sleep(0, result={"request_text": "Returns", "people": []}),
        ask_fn=lambda p, q: asyncio.sleep(0, result=""),
        request_text="Returns desk",
        client_name="Halden Trail",
        virtual_now="2026-12-14T10:00:00Z",
        policy_version="v1",
    )
    repo_dir = tmp_path / "repo"
    builder.generate(repo_dir=repo_dir, mold=mold, order_id="ord-1")
    vault = ExaminerVault(tmp_path / "vault")
    examiner = IndependentExaminer(vault)
    src_root = ROOT / "src"

    verdict, mutations = examiner.examine_executable(
        product_id="halden-trail",
        version="v1",
        repo_dir=repo_dir,
        src_root=src_root,
        domain="returns_and_refunds",
        mold=mold,
        money_repeats=2,
        run_mutations=True,
    )
    assert verdict.passed is True
    assert verdict.mutation_total_count == 10
    assert verdict.mutation_caught_count == 10
    m8 = [m for m in mutations if m.mutation_id == "MUT-8-LIVE-SCHEMA"][0]
    m9 = [m for m in mutations if m.mutation_id == "MUT-9-LIVE-RESPONSE-ENVELOPE"][0]
    m10 = [m for m in mutations if m.mutation_id == "MUT-10-KIT-KEPT-PART"][0]
    assert m8.caught is True
    assert m9.caught is True
    assert m10.caught is True

    # Also verify exact HO-131 evaluation produces $16.00 refund ($24.00 - $8.00 label)
    dec = evaluate_halden_trail(
        order=ho131,
        customer_returns_90d=0,
        signals=extract_customer_signals("Wrong size, tags on"),
        virtual_now="2026-12-14",
        policy=PolicyConfig.for_version("v1"),
    )
    assert dec.outcome_kind == "refund"
    assert dec.payout_cents == 1600


def test_world_client_sanitized_trace_capture(tmp_path: Path) -> None:
    conv_dir = tmp_path / "conversations"
    wc = WorldClient(
        mcp_url="https://example.invalid/mcp",
        factory_token="fact-tok",
        app_token="app-tok",
        conversations_dir=conv_dir,
        product_id="halden-trail",
        run_id="run-trace-1",
    )
    wc._record_world_trace(
        {
            "tool_name": "payments_get_order",
            "arguments": {"order_id": "HO-131", "api_key": "secret-val"},
            "result": {
                "order": {
                    "id": "HO-131",
                    "email": "customer@example.com",
                    "delivered_on": "2026-12-08",
                    "lines": {"L1": {"paid": 2400, "list_price": 2400}},
                }
            },
        }
    )
    trace_file = tmp_path / "deliveries" / "world_traces" / "run-trace-1.jsonl"
    assert trace_file.exists()
    rec = json.loads(trace_file.read_text(encoding="utf-8").strip())
    assert rec["arguments"]["api_key"] == "[REDACTED]"
    assert rec["result"]["order"]["email"] == "[REDACTED_EMAIL]"
    assert rec["result"]["order"]["lines"]["L1"]["paid"] == 2400
