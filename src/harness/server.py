"""FastAPI + Official MCP SDK (MCPServer) Front Door implementing Factory contract v1."""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp, Receive, Scope, Send

from harness.auth import AuthError, verify_simhours_request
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
    """ASGI middleware enforcing Bearer + X-SimHours-Signature on MCP endpoints."""

    def __init__(self, app: ASGIApp, config: HarnessConfig) -> None:
        self.app = app
        self.config = config

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "/")
        if path in {"/healthz", "/readyz"}:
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
                raw_body=raw_body,
                secret=self.config.registration_secret,
                max_age_seconds=self.config.signature_max_age_seconds,
                allow_unsigned_local=self.config.allow_unsigned_local,
            )
        except AuthError as exc:
            resp = JSONResponse({"error": "unauthorized", "detail": str(exc)}, status_code=401)
            await resp(scope, receive, send)
            return

        body_sent = False

        async def replay_receive() -> dict[str, Any]:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": raw_body, "more_body": False}
            return {"type": "http.disconnect"}

        await self.app(scope, replay_receive, send)


def build_mcp_server(
    *,
    config: HarnessConfig,
    db: HarnessDB,
    pipeline: OrderPipeline,
    runtime_manager: BlueGreenRuntimeManager,
) -> MCPServer:
    mcp = MCPServer(
        name=config.harness_name,
        version=config.harness_version,
    )

    @mcp.tool()
    def describe() -> dict[str, Any]:
        """Describe this Factory contract v1 harness, registered coding harnesses, and models."""
        return {
            "contract_version": "1",
            "name": config.harness_name,
            "version": config.harness_version,
            "repo_url": config.harness_repo_url,
            "harnesses": list(REGISTERED_HARNESSES),
            "models": [f"{m.provider}/{m.model_id}" for m in DEFAULT_MODELS],
        }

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
        resolved_product_id = (
            product_id.strip() if product_id and product_id.strip() else slugify_product_id(client_name, order_id)
        )
        order, created = db.create_or_get_order(
            order_id=order_id,
            run_id=run_id,
            kind=kind,
            product_id=resolved_product_id,
            client_name=client_name,
            request_text=request_text,
            world=world,
            virtual_now=virtual_now,
            model_gateway=model_gateway,
        )
        if created or order["state"] == "queued":
            pipeline.enqueue(order)
            msg = f"Order {order_id} accepted ({kind}) for product {order['product_id']}"
        else:
            msg = f"Order {order_id} already recorded (state={order['state']})"

        return {
            "accepted": True,
            "product_id": order["product_id"],
            "message": msg,
        }

    @mcp.tool()
    def order_status(order_id: str) -> dict[str, Any]:
        """Return the current lifecycle state and release details of an order."""
        order = db.get_order(order_id)
        if order is None:
            return {
                "state": "failed",
                "stage": "unknown",
                "note": f"Unknown order_id: {order_id}",
                "release": None,
            }
        return {
            "state": order["state"],
            "stage": order["stage"],
            "note": order["note"],
            "release": order["release"],
        }

    @mcp.tool()
    async def deliver(
        product_id: str,
        request_id: str,
        kind: str,
        virtual_now: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Route a live delivery to the product's active version with strict request_id idempotency."""
        return await runtime_manager.dispatch_delivery(
            product_id=product_id,
            request_id=request_id,
            kind=kind,
            virtual_now=virtual_now,
            payload=payload,
            timeout_seconds=config.default_deliver_timeout_seconds,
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

    mcp_server = build_mcp_server(
        config=cfg,
        db=db,
        pipeline=pipeline,
        runtime_manager=runtime_manager,
    )
    mcp_starlette = mcp_server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        async with mcp_starlette.router.lifespan_context(mcp_starlette):
            yield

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
    app.add_middleware(SimHoursAuthMiddleware, config=cfg)
    return app


app = create_app()
