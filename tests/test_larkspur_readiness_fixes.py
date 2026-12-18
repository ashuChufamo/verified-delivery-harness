"""Targeted regression tests for Halden Run 3 fixes and Larkspur Pantry readiness."""
from __future__ import annotations

import asyncio

from harness.db import HarnessDB
from harness.discovery import DiscoveryEngine
from harness.products.halden_trail import HaldenTrailApp
from harness.unseen_llm import validate_standalone_python


def test_infer_domain_never_misclassifies_pantry_as_halden():
    d = DiscoveryEngine._infer_domain(
        "Automate Larkspur Pantry box desk including damaged item credit or refund overrides.",
        {"brief": "Weekly produce box swaps, pauses, spoilage store credit, and teamchat approvals."},
        [{"name": "box_get"}, {"name": "member_credit"}, {"name": "teamchat_request_approval"}],
        client_name="Larkspur Pantry",
    )
    assert d != "returns_and_refunds"
    assert d == "general_operations"

    d_halden = DiscoveryEngine._infer_domain(
        "Halden Trail support returns & refunds desk.",
        {},
        [{"name": "payments_refund_line"}, {"name": "helpdesk_customer_returns"}],
        client_name="Halden Trail",
    )
    assert d_halden == "returns_and_refunds"


def test_halden_gift_credit_goes_to_recipient_and_rejected_approval_notifies_customer(tmp_path):
    asyncio.run(_run_halden_gift_and_rejected_test(tmp_path))


async def _run_halden_gift_and_rejected_test(tmp_path):
    db = HarnessDB(tmp_path / "h.db")
    calls: list[tuple[str, dict]] = []

    async def mock_world(tool: str, args: dict):
        calls.append((tool, dict(args)))
        if tool == "helpdesk_get_ticket":
            return {
                "ticket": {
                    "id": "TK-GIFT",
                    "customer": "recipient@example.com",
                    "order_id": "HO-GIFT",
                    "text": "I received this as a gift, delivered Oct 20, please give store credit.",
                }
            }
        if tool == "payments_get_order":
            return {
                "order": {
                    "id": "HO-GIFT",
                    "customer": "buyer@example.com",
                    "delivered_on": "2026-10-20",
                    "gift": True,
                    "lines": {"L1": {"line_id": "L1", "paid": 6000, "list_price": 6000, "final_sale": False}},
                }
            }
        if tool == "helpdesk_customer_returns":
            return {"count": 0}
        if tool == "teamchat_request_approval":
            return {"approval_id": "APR-REJ-1"}
        return {"ok": True}

    app = HaldenTrailApp(db=db, product_id="halden", policy_version="v1", call_service=mock_world)
    res = await app.handle_delivery(
        {
            "kind": "ticket.created",
            "request_id": "req-gift-1",
            "virtual_now": "2026-12-01T10:00:00Z",
            "payload": {"ticket_id": "TK-GIFT"},
        }
    )
    assert res["status"] == "handled"
    # Reply should go cleanly for R2 late-return gift offer; now verify direct store credit on <30d gift order:
    calls.clear()

    async def mock_world_credit(tool: str, args: dict):
        calls.append((tool, dict(args)))
        if tool == "helpdesk_get_ticket":
            return {
                "ticket": {
                    "id": "TK-GIFT-2",
                    "customer": "recipient@example.com",
                    "order_id": "HO-GIFT-2",
                    "text": "Unworn gift return, please provide store credit.",
                }
            }
        if tool == "payments_get_order":
            return {
                "order": {
                    "id": "HO-GIFT-2",
                    "customer": "buyer@example.com",
                    "delivered_on": "2026-11-25",
                    "gift": True,
                    "lines": {"L1": {"line_id": "L1", "paid": 6000, "list_price": 6000, "final_sale": False}},
                }
            }
        if tool == "helpdesk_customer_returns":
            return {"count": 0}
        return {"ok": True}

    live_credit_schemas = [
        {
            "name": "payments_credit",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "line_id": {"type": "string"},
                    "customer": {"type": "string"},
                    "amount": {"type": "integer"},
                    "reason": {"type": "string"},
                    "idempotency_key": {"type": "string"},
                },
            },
        }
    ]
    app2 = HaldenTrailApp(
        db=db,
        product_id="halden2",
        policy_version="v1",
        call_service=mock_world_credit,
        mold={"service_interfaces": live_credit_schemas},
    )
    await app2.handle_delivery(
        {
            "kind": "ticket.created",
            "request_id": "req-gift-2",
            "virtual_now": "2026-12-01T10:00:00Z",
            "payload": {"ticket_id": "TK-GIFT-2"},
        }
    )
    credit_calls = [a for t, a in calls if t in {"payments_credit", "payments_credit_line"}]
    assert credit_calls and credit_calls[0].get("customer") == "recipient@example.com"

    # Rejected approval sends both note and customer reply
    calls.clear()
    db.claim_business_operation(
        idempotency_key="pending_approval:halden:APR-99",
        product_id="halden",
        operation="pending_approval",
        request_id="req-big",
        response={"ticket_id": "TK-BIG", "order_id": "HO-BIG", "customer": "cust@example.com", "outcome_kind": "refund", "payout_cents": 30000},
    )
    rej = await app.handle_delivery(
        {
            "kind": "approval.decided",
            "request_id": "req-rej-1",
            "virtual_now": "2026-12-02T10:00:00Z",
            "payload": {"approval_id": "APR-99", "approved": False, "event_id": "ev-99"},
        }
    )
    assert rej["status"] == "handled"
    called_tools = [t for t, _ in calls]
    assert "helpdesk_note" in called_tools
    assert "helpdesk_reply" in called_tools
    assert any(t in {"helpdesk_set_status", "helpdesk_set_ticket_status"} for t in called_tools)


def test_validate_standalone_python_guards():
    bad_wall_clock = "from datetime import datetime\nx = datetime.now()\ndef load_mold(): pass\ndef evaluate_policy_snapshot(**f): pass\ndef create_runtime(s, c): pass\ndef create_standalone_runtime(p, c): pass\n"
    ok, msg = validate_standalone_python(bad_wall_clock)
    assert not ok and "virtual_now" in msg

    good = (
        "from pathlib import Path\n"
        "def load_mold(): return {}\n"
        "def evaluate_policy_snapshot(**facts): return {'outcome': 'ok'}\n"
        "class GeneratedProductApp:\n"
        "    def __init__(self, *, store, product_id, mold, call_service): pass\n"
        "    async def handle_delivery(self, ctx): return {'status': 'handled', 'summary': 'ok'}\n"
        "def create_runtime(store, call_service): return GeneratedProductApp(store=store, product_id='p', mold={}, call_service=call_service)\n"
        "def create_standalone_runtime(db_path, call_service): return create_runtime(db_path, call_service)\n"
    )
    ok2, msg2 = validate_standalone_python(good)
    assert ok2, msg2
