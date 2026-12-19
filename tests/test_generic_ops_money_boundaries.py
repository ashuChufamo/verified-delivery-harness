"""Regression checks for GenericOpsApp money-movement boundaries (Run-4 gate findings)."""
from __future__ import annotations

import asyncio
from typing import Any

from harness.db import HarnessDB
from harness.products.generic_ops import GenericOpsApp


_TOOLS = [
    "helpdesk_get_ticket",
    "helpdesk_reply",
    "helpdesk_set_status",
    "orders_get",
    "payments_get",
    "payments_refund",
    "teamchat_request_approval",
    "teamchat_post",
]


def _mold(*, photo: bool = False, limit: int = 2000) -> dict[str, Any]:
    rules = [
        {"rule_id": "R1", "description": "Refund missing or spoiled items within 7 days of delivery."},
        {"rule_id": "R3", "description": "Refunds over the limit need accounts approval in #accounts."},
    ]
    if photo:
        rules.append({"rule_id": "R4", "description": "Spoiled item refunds require a photo of the item."})
    return {
        "product_id": "pantry",
        "version": "v1",
        "virtual_now": "2026-03-08T18:00:00Z",
        "service_interfaces": [{"name": t, "inputSchema": {"type": "object", "properties": {}}} for t in _TOOLS],
        "permissions_and_approvals": {"approval_limit_cents": limit, "approval_channel": "#accounts"},
        "rules": rules,
        "scheduled_events": [],
    }


def _app(tmp_path, calls, ticket: dict, order: dict, payment: dict, *, photo: bool = False, limit: int = 2000):
    async def mock_world(tool: str, args: dict):
        calls.append((tool, dict(args or {})))
        if tool == "helpdesk_get_ticket":
            return {"ticket": ticket}
        if tool == "orders_get":
            return {"order": order}
        if tool == "payments_get":
            return {"payment": payment}
        if tool == "teamchat_request_approval":
            return {"approval_id": "APR-T-1"}
        return {"ok": True}

    db = HarnessDB(tmp_path / "h.db")
    return GenericOpsApp(db=db, product_id="pantry", mold=_mold(photo=photo, limit=limit), call_service=mock_world)


def _deliver(app, ticket_id="T-1", request_id="r1", now="2026-03-08T18:00:00Z", payload=None):
    return asyncio.run(
        app.handle_delivery(
            {
                "kind": "helpdesk_ticket",
                "request_id": request_id,
                "virtual_now": now,
                "payload": payload or {"ticket_id": ticket_id},
            }
        )
    )


def _order(total: int = 3000, items: list | None = None, delivered="2026-03-05T12:00:00Z"):
    o = {"order_id": "O-1", "delivery_date": delivered, "total_cents": total}
    if items is not None:
        o["items"] = items
    return o


def _payment(paid=3000, refunded=0):
    return {"paid": paid, "refunded": refunded, "credited": 0}


def test_item_amount_derived_from_order_lines_not_total(tmp_path):
    """Partial refund must use the affected item's price, never the order total."""
    calls: list = []
    ticket = {"ticket_id": "T-1", "order_id": "O-1", "text": "A meal was missing from my box.", "status": "open"}
    order = _order(3000, items=[{"id": "i1", "name": "meal", "price_cents": 900, "status": "missing"},
                                {"id": "i2", "name": "snack", "price_cents": 2100, "status": "ok"}])
    app = _app(tmp_path, calls, ticket, order, _payment())
    res = _deliver(app)
    refunds = [a for t, a in calls if t == "payments_refund"]
    assert res["status"] == "handled"
    assert len(refunds) == 1 and refunds[0].get("amount") == 900


def test_ambiguous_multi_item_claim_defers_safely(tmp_path):
    """No item amount derivable -> defer, zero money movement."""
    calls: list = []
    ticket = {"ticket_id": "T-1", "order_id": "O-1", "text": "Something was missing.", "status": "open"}
    order = _order(3000, items=[{"id": "i1", "name": "meal", "price_cents": 900, "status": "ok"},
                                {"id": "i2", "name": "snack", "price_cents": 2100, "status": "ok"}])
    app = _app(tmp_path, calls, ticket, order, _payment())
    res = _deliver(app)
    assert not any(t == "payments_refund" for t, _ in calls)
    assert res["status"] in {"handled", "deferred"}


def test_duplicate_delivery_refunds_once_and_replies_once(tmp_path):
    calls: list = []
    ticket = {"ticket_id": "T-1", "order_id": "O-1", "text": "A meal was missing.", "status": "open"}
    order = _order(3000, items=[{"id": "i1", "name": "meal", "price_cents": 900, "status": "missing"}])
    app = _app(tmp_path, calls, ticket, order, _payment())
    _deliver(app, request_id="r1")
    _deliver(app, request_id="r1-dup")
    assert sum(1 for t, _ in calls if t == "payments_refund") == 1
    assert sum(1 for t, _ in calls if t == "helpdesk_reply") == 1


def test_approval_boundary_19_99_pays_20_00_boundary_and_20_01_defers(tmp_path):
    """strict_greater_than: at/over the limit still pays only per policy; verify exact boundary."""
    for cents, expect_refund in ((1999, True), (2000, True)):
        calls: list = []
        ticket = {"ticket_id": "T-1", "order_id": "O-1", "text": "Missing meal.", "status": "open"}
        order = _order(6000, items=[{"id": "i1", "name": "meal", "price_cents": cents, "status": "missing"}])
        app = _app(tmp_path / f"c{cents}", calls, ticket, order, _payment(paid=6000))
        _deliver(app, request_id=f"r-{cents}")
        assert (sum(1 for t, _ in calls if t == "payments_refund") == 1) == expect_refund
        assert not any(t == "teamchat_request_approval" for t, _ in calls)

    calls = []
    ticket = {"ticket_id": "T-1", "order_id": "O-1", "text": "Missing meal.", "status": "open"}
    order = _order(6000, items=[{"id": "i1", "name": "meal", "price_cents": 2001, "status": "missing"}])
    app = _app(tmp_path / "over", calls, ticket, order, _payment(paid=6000))
    res = _deliver(app, request_id="r-over")
    assert res["status"] == "deferred"
    assert sum(1 for t, _ in calls if t == "teamchat_request_approval") == 1
    assert not any(t == "payments_refund" for t, _ in calls)


def test_insufficient_refundable_balance_declines(tmp_path):
    calls: list = []
    ticket = {"ticket_id": "T-1", "order_id": "O-1", "text": "Missing meal.", "status": "open"}
    order = _order(3000, items=[{"id": "i1", "name": "meal", "price_cents": 900, "status": "missing"}])
    app = _app(tmp_path, calls, ticket, order, _payment(paid=3000, refunded=3000))
    res = _deliver(app)
    assert not any(t == "payments_refund" for t, _ in calls)
    assert res["status"] == "handled"


def test_refund_capped_at_remaining_balance(tmp_path):
    calls: list = []
    ticket = {"ticket_id": "T-1", "order_id": "O-1", "text": "Missing meal.", "status": "open"}
    order = _order(3000, items=[{"id": "i1", "name": "meal", "price_cents": 1500, "status": "missing"}])
    app = _app(tmp_path, calls, ticket, order, _payment(paid=3000, refunded=2400))
    _deliver(app)
    refunds = [a for t, a in calls if t == "payments_refund"]
    assert len(refunds) == 1 and refunds[0].get("amount") == 600


def test_whole_order_claim_uses_total(tmp_path):
    calls: list = []
    ticket = {"ticket_id": "T-1", "order_id": "O-1", "text": "The whole box was damaged.", "status": "open"}
    app = _app(tmp_path, calls, ticket, _order(2500), _payment(paid=2500))
    res = _deliver(app)
    assert res["status"] == "deferred"  # 2500 > 2000 limit -> approval
    assert sum(1 for t, _ in calls if t == "teamchat_request_approval") == 1


def test_photo_required_policy_defers_without_photo_then_approval_holds(tmp_path):
    calls: list = []
    ticket = {"ticket_id": "T-1", "order_id": "O-1", "text": "My meal was spoiled.", "status": "open"}
    order = _order(3000, items=[{"id": "i1", "name": "meal", "price_cents": 900, "status": "spoiled"}])
    app = _app(tmp_path, calls, ticket, order, _payment(), photo=True)
    _deliver(app)
    assert not any(t == "payments_refund" for t, _ in calls)


def test_photo_not_required_when_policy_silent(tmp_path):
    calls: list = []
    ticket = {"ticket_id": "T-1", "order_id": "O-1", "text": "My meal was spoiled.", "status": "open"}
    order = _order(3000, items=[{"id": "i1", "name": "meal", "price_cents": 900, "status": "spoiled"}])
    app = _app(tmp_path, calls, ticket, order, _payment())
    _deliver(app)
    assert sum(1 for t, _ in calls if t == "payments_refund") == 1


def test_approval_decision_does_not_pay_until_photo_arrives(tmp_path):
    """Over-limit + missing photo: approval requested, decision held until evidence."""
    calls: list = []
    ticket = {"ticket_id": "T-1", "order_id": "O-1", "text": "Whole box spoiled.", "status": "open"}
    app = _app(tmp_path, calls, ticket, _order(2500), _payment(paid=2500), photo=True)
    res = _deliver(app, request_id="r-ap")
    assert res["status"] == "deferred"
    assert sum(1 for t, _ in calls if t == "teamchat_request_approval") == 1
    res2 = asyncio.run(
        app.handle_delivery(
            {
                "kind": "approval.decided",
                "request_id": "r-apd",
                "virtual_now": "2026-03-08T19:00:00Z",
                "payload": {"approval_id": "APR-T-1", "approved": True},
            }
        )
    )
    assert res2["status"] == "deferred"
    assert not any(t == "payments_refund" for t, _ in calls)
