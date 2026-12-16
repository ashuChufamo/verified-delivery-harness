"""Change-over concurrency & failure stress tests (Item 7)."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest

from harness.config import HarnessConfig
from harness.db import HarnessDB
from harness.ledger import LedgerRecorder
from harness.products.halden_trail import HaldenTrailApp
from harness.runtime_manager import BlueGreenRuntimeManager
from harness.world_client import WorldClient


@pytest.mark.anyio
async def test_concurrent_changeover_inflight_slow_v1_boundary_duplicates_and_restart(tmp_path: Path):
    db = HarnessDB(tmp_path / "stress.db")
    rt = BlueGreenRuntimeManager(db, tmp_path / "deliveries")
    refunds: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    async def mock_svc(tool: str, args: dict[str, Any]) -> Any:
        if tool == "helpdesk_get_ticket":
            tid = args["ticket_id"]
            if tid == "T-SLOW":
                await asyncio.sleep(0.15)  # Simulate in-flight v1 work spanning cutover
                return {"ticket_id": tid, "order_id": "ORD-SLOW", "customer_email": "s@e.com", "message": "Unused jacket"}
            if tid == "T-PEND":
                return {"ticket_id": tid, "order_id": "ORD-PEND", "customer_email": "p@e.com", "message": "Unused tent"}
            return {"ticket_id": tid, "order_id": "ORD-NEW", "customer_email": "n@e.com", "message": "Unused jacket"}
        if tool == "payments_get_order":
            oid = args["order_id"]
            paid = 42000 if oid == "ORD-PEND" else 18000
            return {"order_id": oid, "customer_email": "c@e.com", "delivery_date": "2026-12-01", "shipping_fee_cents": 0, "gift": False, "open_dispute": False, "lines": [{"line_id": "L1", "price_paid_cents": paid, "final_sale": False, "already_refunded_cents": 0}]}
        if tool == "helpdesk_customer_returns":
            return {"count": 0}
        if tool == "teamchat_request_approval":
            return {"approval_id": f"APPR-{args['ticket_id']}"}
        if tool == "payments_refund":
            ik = args["idempotency_key"]
            if ik not in seen_keys:
                seen_keys.add(ik)
                refunds.append(args)
            return {"ok": True}
        return {"ok": True}

    app_v1 = HaldenTrailApp(db=db, product_id="halden", policy_version="v1", call_service=mock_svc)
    app_v2 = HaldenTrailApp(db=db, product_id="halden", policy_version="v2", call_service=mock_svc)

    db.record_release(product_id="halden", run_id="r1", order_id="o1", version="v1", commit_sha="sha1", repo_url="local", make_live=True)
    await rt.deploy_candidate(product_id="halden", version="v1", commit_sha="sha1", repo_url="local", mold={}, handler=app_v1.handle_delivery)

    # 1. Start T-PEND on v1 (deferred for $412 approval)
    d_pend = await rt.dispatch_delivery(
        product_id="halden", request_id="req-pend", kind="ticket.created",
        virtual_now="2026-12-14T10:00:00Z", payload={"ticket_id": "T-PEND"},
    )
    assert d_pend["status"] == "deferred" and d_pend["served_by_version"] == "v1"

    # 2. Launch slow in-flight v1 request + duplicate crossing boundary + failed v2 health check + successful v2 deploy concurrently!
    async def run_slow_v1():
        return await rt.dispatch_delivery(
            product_id="halden", request_id="req-slow-1", kind="ticket.created",
            virtual_now="2026-12-14T10:01:00Z", payload={"ticket_id": "T-SLOW"},
        )

    async def fail_health():
        return False

    async def upgrade_flow():
        await asyncio.sleep(0.03)  # Let T-SLOW enter v1
        # Failed health check must NOT cut over or drop T-SLOW
        with pytest.raises(RuntimeError, match="failed pre-switch health check"):
            await rt.deploy_candidate(
                product_id="halden", version="v2", commit_sha="sha2-bad", repo_url="local",
                mold={}, handler=app_v2.handle_delivery, health_check_fn=fail_health,
            )
        assert rt.get_active_version("halden") == "v1"

        # Request arriving while v2 failed/building still served cleanly by v1
        mid_res = await rt.dispatch_delivery(
            product_id="halden", request_id="req-during-build", kind="ticket.created",
            virtual_now="2026-12-14T10:02:00Z", payload={"ticket_id": "T-MID"},
        )
        assert mid_res["served_by_version"] == "v1"

        # Healthy v2 deployment succeeds atomically while T-SLOW is still finishing
        db.record_release(product_id="halden", run_id="r1", order_id="o2", version="v2", commit_sha="sha2", repo_url="local", make_live=True)
        await rt.deploy_candidate(
            product_id="halden", version="v2", commit_sha="sha2", repo_url="local",
            mold={}, handler=app_v2.handle_delivery,
        )
        assert rt.get_active_version("halden") == "v2"

    res_slow, _ = await asyncio.gather(run_slow_v1(), upgrade_flow())
    assert res_slow["served_by_version"] == "v1" and res_slow["status"] == "handled"

    # 3. Duplicate of T-SLOW crossing boundary under a NEW request_id stays pinned to v1 and executes ZERO duplicate refunds!
    res_cross_dup = await rt.dispatch_delivery(
        product_id="halden", request_id="req-slow-after-switch-new-id", kind="ticket.created",
        virtual_now="2026-12-14T10:03:00Z", payload={"ticket_id": "T-SLOW"},
    )
    assert res_cross_dup["served_by_version"] == "v1"
    assert len([r for r in refunds if r["order_id"] == "ORD-SLOW"]) == 1

    # 4. Restart RuntimeManager during change-over & resolve pending v1 approval AFTER v2 is live!
    rt_restarted = BlueGreenRuntimeManager(db, tmp_path / "deliveries")
    rt_restarted.rehydrate_slot(product_id="halden", version="v1", commit_sha="sha1", repo_url="local", mold={}, handler=app_v1.handle_delivery, is_live=False)
    rt_restarted.rehydrate_slot(product_id="halden", version="v2", commit_sha="sha2", repo_url="local", mold={}, handler=app_v2.handle_delivery, is_live=True)

    d_pend_appr = await rt_restarted.dispatch_delivery(
        product_id="halden", request_id="req-pend-appr", kind="approval.decided",
        virtual_now="2026-12-14T10:10:00Z",
        payload={"ticket_id": "T-PEND", "approval_id": "APPR-T-PEND", "event_id": "evt-pend", "approved": True},
    )
    assert d_pend_appr["served_by_version"] == "v1"
    assert len([r for r in refunds if r["order_id"] == "ORD-PEND"]) == 1

    # 5. New post-change ticket T-NEW goes to v2 ($172 > $150 requires approval!)
    d_new = await rt_restarted.dispatch_delivery(
        product_id="halden", request_id="req-new-v2", kind="ticket.created",
        virtual_now="2026-12-14T10:15:00Z", payload={"ticket_id": "T-NEW"},
    )
    assert d_new["served_by_version"] == "v2" and d_new["status"] == "deferred"


def test_failed_report_change_live_keeps_v2_serving_without_duplication(tmp_path: Path):
    """Verify failed report_change_live records retry_needed, keeps v2 live, and never reports prematurely."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from starlette.testclient import TestClient
    from harness.auth import compute_signature
    from harness.server import create_app

    events: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            method = body.get("method")
            params = body.get("params") or {}
            rpc_id = body.get("id", 1)
            if method == "tools/list":
                self._send(200, {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": []}})
                return
            if method == "tools/call":
                name = params.get("name")
                events.append(name)
                if name == "report_change_live":
                    self._send(500, {"error": "report_change_live failed"})
                    return
                if name == "world_brief":
                    out = {"request_text": "Returns desk", "people": []}
                else:
                    out = {"ok": True}
                self._send(200, {"jsonrpc": "2.0", "id": rpc_id, "result": {"content": [{"type": "text", "text": json.dumps(out)}], "isError": False}})

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    h, p = srv.server_address
    wurl = f"http://{h}:{p}/mcp"

    try:
        secret = "rc-sec"
        cfg = HarnessConfig(
            repo_root=tmp_path, host="127.0.0.1", port=8000, registration_secret=secret,
            signature_max_age_seconds=300, allow_unsigned_local=False, harness_name="vdh",
            harness_version="0.1.0", harness_repo_url="local", workdir=tmp_path / "w",
            examiner_dir=tmp_path / "v", db_path=tmp_path / "w" / "h.db", ledger_dir=tmp_path / "l",
            conversations_dir=tmp_path / "c", deliveries_dir=tmp_path / "d", git_remote="",
            model_openai_base_url="", model_anthropic_base_url="", model_api_key="", budget_usd=5.0,
            github_token="", github_owner="", git_author_name="bot", git_author_email="bot@local",
            default_deliver_timeout_seconds=10.0,
        )
        app = create_app(cfg)

        def call(c, tool, args):
            raw = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}).encode()
            ts = int(time.time())
            r = c.post("/mcp", content=raw, headers={"Authorization": f"Bearer {secret}", "X-SimHours-Signature": f"t={ts},v1={compute_signature(secret, ts, raw)}", "Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
            assert r.status_code == 200
            return json.loads(r.json()["result"]["content"][0]["text"])

        with TestClient(app) as c:
            wobj = {"mcp_url": wurl, "factory_token": "fac", "app_token": "app"}
            call(c, "submit_order", {"order_id": "o1", "run_id": "r-rc", "kind": "new_product", "client_name": "Halden Trail", "request_text": "Refund desk", "world": wobj, "virtual_now": "2026-12-14T10:00:00Z"})
            for _ in range(400):
                if call(c, "order_status", {"order_id": "o1"})["state"] == "live":
                    break
                time.sleep(0.05)
            call(c, "submit_order", {"order_id": "o2", "run_id": "r-rc", "kind": "change", "product_id": "halden-trail", "client_name": "Halden Trail", "request_text": "Holiday policy: Orders delivered Nov 15 to Dec 31 get 45 days for a full refund. 10% bonus after label fee. Approval limit drops to $150.", "world": wobj, "virtual_now": "2026-12-14T12:00:00Z"})
            for _ in range(400):
                st2 = call(c, "order_status", {"order_id": "o2"})
                if st2["state"] in {"live", "failed"} and st2["stage"] in {"live", "live_notify_retry_pending", "failed"}:
                    break
                time.sleep(0.05)
            assert st2["state"] == "live" and st2["stage"] == "live_notify_retry_pending"
            assert app.state.runtime_manager.get_active_version("halden-trail") == "v2"
            assert "report_change_live" in events
    finally:
        srv.shutdown()
