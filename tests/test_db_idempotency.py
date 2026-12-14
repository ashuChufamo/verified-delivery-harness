from pathlib import Path

from harness.db import HarnessDB


def test_transport_and_business_idempotency_separation(tmp_path: Path):
    db = HarnessDB(tmp_path / "test.db")

    # 1. Order idempotency
    o1, created1 = db.create_or_get_order(
        order_id="ord-1",
        run_id="run-1",
        kind="new_product",
        product_id="halden",
        client_name="Halden Trail",
        request_text="Build refund desk",
        world={},
        virtual_now="2026-12-14T10:00:00Z",
        model_gateway=None,
    )
    o2, created2 = db.create_or_get_order(
        order_id="ord-1",
        run_id="run-1",
        kind="new_product",
        product_id="halden",
        client_name="Halden Trail",
        request_text="Build refund desk",
        world={},
        virtual_now="2026-12-14T10:00:00Z",
        model_gateway=None,
    )
    assert created1 is True
    assert created2 is False
    assert o1["order_id"] == o2["order_id"]

    # 2. Transport idempotency on request_id
    r1, ins1 = db.record_delivery_if_absent(
        request_id="req-1",
        product_id="halden",
        run_id="run-1",
        kind="ticket.created",
        virtual_now="2026-12-14T11:00:00Z",
        payload={"ticket_id": "T-1"},
        status="handled",
        served_by_version="v1",
        summary="Refunded $172",
    )
    r2, ins2 = db.record_delivery_if_absent(
        request_id="req-1",
        product_id="halden",
        run_id="run-1",
        kind="ticket.created",
        virtual_now="2026-12-14T11:00:00Z",
        payload={"ticket_id": "T-1"},
        status="rejected",
        served_by_version="v2",
        summary="Should not overwrite",
    )
    assert ins1 is True
    assert ins2 is False
    assert r1 == r2
    assert r2["served_by_version"] == "v1"

    # 3. Business idempotency across distinct request_ids
    b1, c1 = db.claim_business_operation(
        idempotency_key="refund:T-1:line-1",
        product_id="halden",
        operation="refund",
        request_id="req-1",
        response={"refund_cents": 17200},
    )
    b2, c2 = db.claim_business_operation(
        idempotency_key="refund:T-1:line-1",
        product_id="halden",
        operation="refund",
        request_id="req-2-new-id",
        response={"refund_cents": 99999},
    )
    assert c1 is True
    assert c2 is False
    assert b1 == b2 == {"refund_cents": 17200}

    # 4. Ticket policy version pinning across upgrades
    pv1 = db.pin_or_get_ticket_policy(
        product_id="halden",
        ticket_id="T-old",
        current_policy_version="v1",
        opened_virtual_now="2026-12-14T11:00:00Z",
    )
    pv2 = db.pin_or_get_ticket_policy(
        product_id="halden",
        ticket_id="T-old",
        current_policy_version="v2",
        opened_virtual_now="2026-12-14T15:00:00Z",
    )
    assert pv1 == "v1"
    assert pv2 == "v1"
