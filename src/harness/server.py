"""FastAPI + Official MCP SDK (MCPServer) Front Door implementing Factory contract v1."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
from typing import Any, Literal

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp, Receive, Scope, Send

from harness.auth import AuthError, verify_simhours_request, verify_standard_webhook
from harness.relay import run_relay_loop
from harness.budget import BudgetGuard
from harness.config import HarnessConfig
from harness.db import HarnessDB
from harness.examiner_isolation import ExaminerVault
from harness.git_ops import HarnessGitManager
from harness.ledger import LedgerRecorder
from harness.pipeline import OrderPipeline, slugify_product_id
from harness.router import DEFAULT_MODELS, REGISTERED_HARNESSES, StageRouter
from harness.runtime_manager import BlueGreenRuntimeManager


class SimHoursAuthMiddleware:
    """ASGI middleware enforcing Standard Webhooks or Bearer+HMAC on MCP endpoints, with webhook-id dedup."""

    def __init__(self, app: ASGIApp, config: HarnessConfig, db: HarnessDB) -> None:
        self.app = app
        self.config = config
        self.db = db

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "/")
        if path in {"/healthz", "/readyz"} or path == "/hooks" or path.startswith("/hooks/"):
            await self.app(scope, receive, send)
            return

        # Read full raw body once and replay it downstream so HMAC matches exact bytes
        chunks: list[bytes] = []
        more_body = True
        while more_body:
            message = await receive()
            if message["type"] == "http.request":
                chunks.append(message.get("body", b""))
                more_body = message.get("more_body", False)
            elif message["type"] == "http.disconnect":
                more_body = False
        raw_body = b"".join(chunks)

        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }
        try:
            verify_simhours_request(
                authorization_header=headers.get("authorization"),
                signature_header=headers.get("x-simhours-signature"),
                webhook_id=headers.get("webhook-id"),
                webhook_timestamp=headers.get("webhook-timestamp"),
                webhook_signature=headers.get("webhook-signature"),
                raw_body=raw_body,
                secret=self.config.registration_secret,
                max_age_seconds=self.config.signature_max_age_seconds,
                allow_unsigned_local=self.config.allow_unsigned_local,
            )
        except AuthError as exc:
            resp = JSONResponse({"error": "unauthorized", "detail": str(exc)}, status_code=401)
            await resp(scope, receive, send)
            return

        webhook_id = headers.get("webhook-id", "").strip()
        if webhook_id:
            cached = self.db.get_webhook_receipt(webhook_id)
            if cached is not None:
                resp = Response(
                    content=cached["body_text"],
                    status_code=int(cached["status_code"]),
                    media_type=cached["content_type"] or "application/json",
                )
                await resp(scope, receive, send)
                return

        body_sent = False

        async def replay_receive() -> dict[str, Any]:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": raw_body, "more_body": False}
            return {"type": "http.disconnect"}

        if not webhook_id:
            await self.app(scope, replay_receive, send)
            return

        status_code = 200
        resp_headers: list[tuple[bytes, bytes]] = []
        body_parts: list[bytes] = []

        async def capture_send(message: dict[str, Any]) -> None:
            nonlocal status_code, resp_headers
            if message["type"] == "http.response.start":
                status_code = message["status"]
                resp_headers = list(message.get("headers", []))
            elif message["type"] == "http.response.body":
                body_parts.append(message.get("body", b""))
            await send(message)

        await self.app(scope, replay_receive, capture_send)
        if 200 <= status_code < 300:
            ctype = "application/json"
            for hk, hv in resp_headers:
                if hk.decode("latin-1").lower() == "content-type":
                    ctype = hv.decode("latin-1")
                    break
            self.db.record_webhook_receipt(
                webhook_id=webhook_id,
                status_code=status_code,
                content_type=ctype,
                body_text=b"".join(body_parts).decode("utf-8", errors="replace"),
            )


def make_factory_dispatcher(
    *,
    config: HarnessConfig,
    db: HarnessDB,
    pipeline: OrderPipeline,
    runtime_manager: BlueGreenRuntimeManager,
):
    """Shared dispatcher for both MCP HTTP tools and Relay calls."""

    async def dispatch(name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "describe":
            return {
                "contract_version": "1",
                "name": config.harness_name,
                "version": config.harness_version,
                "repo_url": config.harness_repo_url,
                "harnesses": list(REGISTERED_HARNESSES),
                "models": [f"{m.provider}/{m.model_id}" for m in DEFAULT_MODELS],
            }
        if name == "submit_order":
            order_id = str(args["order_id"])
            raw_pid = args.get("product_id")
            resolved_product_id = (
                str(raw_pid).strip()
                if raw_pid and str(raw_pid).strip()
                else slugify_product_id(str(args["client_name"]), order_id)
            )
            order, created = db.create_or_get_order(
                order_id=order_id,
                run_id=str(args["run_id"]),
                kind=str(args["kind"]),
                product_id=resolved_product_id,
                client_name=str(args["client_name"]),
                request_text=str(args["request_text"]),
                world=dict(args.get("world") or {}),
                virtual_now=str(args["virtual_now"]),
                model_gateway=args.get("model_gateway"),
            )
            if created or order["state"] == "queued":
                pipeline.enqueue(order)
            msg = f"Order {order_id} accepted ({order['kind']}) for product {order['product_id']}"
            return {"accepted": True, "product_id": order["product_id"], "message": msg}
        if name == "order_status":
            order = db.get_order(str(args["order_id"]))
            if order is None:
                return {
                    "state": "failed",
                    "stage": "unknown",
                    "note": f"Unknown order_id: {args['order_id']}",
                    "release": None,
                }
            rel = order["release"]
            rel_str = (
                str(rel["version"])
                if isinstance(rel, dict) and "version" in rel
                else (str(rel) if rel is not None else None)
            )
            return {
                "state": order["state"],
                "stage": order["stage"],
                "note": order["note"],
                "release": rel_str,
            }
        if name == "deliver":
            pid = str(args["product_id"])
            live_rel = db.get_live_release(pid)
            res = await runtime_manager.dispatch_delivery(
                product_id=pid,
                request_id=str(args["request_id"]),
                kind=str(args["kind"]),
                virtual_now=str(args["virtual_now"]),
                payload=dict(args.get("payload") or {}),
                run_id=live_rel.get("run_id") if live_rel else None,
                timeout_seconds=config.default_deliver_timeout_seconds,
            )
            if isinstance(res.get("summary"), str) and len(res["summary"]) > 2000:
                res = {**res, "summary": res["summary"][:1997] + "..."}
            return res
        raise ValueError(f"Unknown Factory tool: {name}")

    return dispatch


def build_mcp_server(
    *,
    config: HarnessConfig,
    dispatch_tool: Any,
) -> MCPServer:
    mcp = MCPServer(
        name=config.harness_name,
        version=config.harness_version,
    )

    @mcp.tool()
    async def describe() -> dict[str, Any]:
        """Describe this Factory contract v1 harness, registered coding harnesses, and models."""
        return await dispatch_tool("describe", {})

    @mcp.tool()
    async def submit_order(
        order_id: str,
        run_id: str,
        kind: Literal["new_product", "change"],
        client_name: str,
        request_text: str,
        world: dict[str, Any],
        virtual_now: str,
        product_id: str | None = None,
        model_gateway: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Accept a new product or change order idempotently and run the factory pipeline asynchronously."""
        return await dispatch_tool(
            "submit_order",
            {
                "order_id": order_id,
                "run_id": run_id,
                "kind": kind,
                "client_name": client_name,
                "request_text": request_text,
                "world": world,
                "virtual_now": virtual_now,
                "product_id": product_id,
                "model_gateway": model_gateway,
            },
        )

    @mcp.tool()
    async def order_status(order_id: str) -> dict[str, Any]:
        """Return the current lifecycle state and release version string of an order."""
        return await dispatch_tool("order_status", {"order_id": order_id})

    @mcp.tool()
    async def deliver(
        product_id: str,
        request_id: str,
        kind: str,
        virtual_now: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Route a live delivery to the product's active version with strict request_id idempotency."""
        return await dispatch_tool(
            "deliver",
            {
                "product_id": product_id,
                "request_id": request_id,
                "kind": kind,
                "virtual_now": virtual_now,
                "payload": payload,
            },
        )

    return mcp


def create_app(
    config: HarnessConfig | None = None,
    *,
    service_caller_factory: Any = None,
    health_check_override: Any = None,
    broken_mutant_override: str | None = None,
) -> FastAPI:
    cfg = config or HarnessConfig.from_env()
    cfg.ensure_dirs()

    db = HarnessDB(cfg.db_path)
    ledger = LedgerRecorder(db, cfg.ledger_dir)
    budget_guard = BudgetGuard(db, cfg.budget_usd)
    router = StageRouter()
    examiner_vault = ExaminerVault(cfg.examiner_dir)
    git_manager = HarnessGitManager(cfg)
    runtime_manager = BlueGreenRuntimeManager(db, cfg.deliveries_dir)
    pipeline = OrderPipeline(
        config=cfg,
        db=db,
        ledger=ledger,
        budget_guard=budget_guard,
        router=router,
        examiner_vault=examiner_vault,
        git_manager=git_manager,
        runtime_manager=runtime_manager,
        service_caller_factory=service_caller_factory,
        health_check_override=health_check_override,
        broken_mutant_override=broken_mutant_override,
    )
    pipeline.rehydrate_existing_releases()

    dispatch_tool = make_factory_dispatcher(
        config=cfg,
        db=db,
        pipeline=pipeline,
        runtime_manager=runtime_manager,
    )
    mcp_server = build_mcp_server(config=cfg, dispatch_tool=dispatch_tool)
    mcp_starlette = mcp_server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    async def process_world_webhook(
        event: dict[str, Any], wh_id: str, target_id: str = ""
    ) -> dict[str, Any]:
        ev_type = str(event.get("type") or "")
        ev_ts = str(event.get("timestamp") or "")
        data = dict(event.get("data") or {})

        orders = db.list_orders(target_id or None)
        matched_product = target_id or ""
        if not matched_product:
            approval_id = str(data.get("approval_id") or "")
            if approval_id:
                for rel in db.list_releases():
                    pid_cand = rel["product_id"]
                    if db.get_business_operation(f"pending_approval:{pid_cand}:{approval_id}") is not None:
                        matched_product = pid_cand
                        break
            if not matched_product and orders:
                matched_product = orders[0]["product_id"]

        if ev_type == "approval.decided" and matched_product:
            live_rel = db.get_live_release(matched_product)
            res = await runtime_manager.dispatch_delivery(
                product_id=matched_product,
                request_id=f"webhook:{wh_id or data.get('approval_id', 'appr')}",
                kind="approval.decided",
                virtual_now=ev_ts or (orders[0]["virtual_now"] if orders else ""),
                payload={
                    **data,
                    "event_id": wh_id or data.get("event_id") or data.get("approval_id"),
                    "approved": str(data.get("decision", "")).lower() == "approved"
                    if "decision" in data
                    else bool(data.get("approved", False)),
                },
                run_id=live_rel.get("run_id") if live_rel else None,
                timeout_seconds=cfg.default_deliver_timeout_seconds,
            )
            return {"ok": True, "result": res}
        if ev_type == "refund.settled":
            refund_id = str(data.get("refund_id") or wh_id or "settled")
            db.claim_business_operation(
                idempotency_key=f"refund_settled:{matched_product or 'global'}:{refund_id}",
                product_id=matched_product or "global",
                operation="refund_settled",
                request_id=f"webhook:{wh_id or refund_id}",
                response=data,
            )
            return {"ok": True, "type": ev_type, "refund_id": refund_id}
        return {"ok": True, "type": ev_type}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        stop_event = asyncio.Event()
        relay_task: asyncio.Task[None] | None = None
        async with mcp_starlette.router.lifespan_context(mcp_starlette):
            if cfg.relay_key:
                relay_task = asyncio.create_task(
                    run_relay_loop(
                        relay_url=cfg.relay_url,
                        relay_key=cfg.relay_key,
                        invoke_tool=dispatch_tool,
                        invoke_webhook=lambda ev, wh_id: process_world_webhook(ev, wh_id),
                        harness_version=cfg.harness_version,
                        stop_event=stop_event,
                    )
                )
            try:
                yield
            finally:
                stop_event.set()
                if relay_task is not None:
                    relay_task.cancel()
                    try:
                        await relay_task
                    except asyncio.CancelledError:
                        pass

    app = FastAPI(title=cfg.harness_name, version=cfg.harness_version, lifespan=lifespan)
    app.state.harness_config = cfg
    app.state.db = db
    app.state.ledger = ledger
    app.state.budget_guard = budget_guard
    app.state.pipeline = pipeline
    app.state.runtime_manager = runtime_manager

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "version": cfg.harness_version}

    @app.post("/hooks")
    @app.post("/hooks/{target_id:path}")
    async def world_webhook_receiver(request: Request, target_id: str = "") -> Response:
        raw_body = await request.body()
        headers = {k.lower(): v for k, v in request.headers.items()}
        wh_id = headers.get("webhook-id", "").strip()
        if wh_id:
            cached = db.get_webhook_receipt(f"hook:{wh_id}")
            if cached is not None:
                return Response(
                    content=cached["body_text"],
                    status_code=int(cached["status_code"]),
                    media_type=cached["content_type"] or "application/json",
                )

        # Resolve candidate webhook secrets from recorded orders (most recent first)
        orders = db.list_orders(target_id or None)
        secrets = [
            str((o.get("world") or {}).get("webhook_secret", "")).strip()
            for o in orders
            if isinstance(o.get("world"), dict) and (o.get("world") or {}).get("webhook_secret")
        ]
        if cfg.registration_secret and cfg.registration_secret not in secrets:
            secrets.append(cfg.registration_secret)

        verified = False
        for sec in secrets:
            try:
                verify_standard_webhook(
                    webhook_id=headers.get("webhook-id"),
                    webhook_timestamp=headers.get("webhook-timestamp"),
                    webhook_signature=headers.get("webhook-signature"),
                    raw_body=raw_body,
                    secret=sec,
                    max_age_seconds=cfg.signature_max_age_seconds,
                )
                verified = True
                break
            except AuthError:
                continue

        if not verified and not cfg.allow_unsigned_local:
            return JSONResponse({"error": "unauthorized", "detail": "Invalid world webhook signature"}, status_code=401)

        event = json.loads(raw_body.decode("utf-8"))
        out = await process_world_webhook(event, wh_id, target_id=target_id)
        body_text = json.dumps(out)

        if wh_id:
            db.record_webhook_receipt(
                webhook_id=f"hook:{wh_id}",
                status_code=200,
                content_type="application/json",
                body_text=body_text,
            )
        return Response(content=body_text, status_code=200, media_type="application/json")

    # Support both `/mcp` and `/` for Sim Hours registration flexibility
    @app.api_route("/", methods=["GET", "POST", "DELETE"])
    async def root_mcp_proxy(request: Request) -> Response:
        scope = dict(request.scope)
        scope["path"] = "/mcp"
        scope["raw_path"] = b"/mcp"

        status_code = 200
        headers: list[tuple[bytes, bytes]] = []
        body_parts: list[bytes] = []

        async def capture_send(message: dict[str, Any]) -> None:
            nonlocal status_code, headers
            if message["type"] == "http.response.start":
                status_code = message["status"]
                headers = list(message.get("headers", []))
            elif message["type"] == "http.response.body":
                body_parts.append(message.get("body", b""))

        await mcp_starlette(scope, request.receive, capture_send)
        resp = Response(content=b"".join(body_parts), status_code=status_code)
        for k, v in headers:
            resp.raw_headers.append((k, v))
        return resp

    app.mount("/", mcp_starlette)
    app.add_middleware(SimHoursAuthMiddleware, config=cfg, db=db)
    return app


app = create_app()
