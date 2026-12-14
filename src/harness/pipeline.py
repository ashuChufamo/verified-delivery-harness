"""Background order pipeline orchestrating discovery, mold, build, isolated gate, and blue-green deploy."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from harness.budget import BudgetGuard
from harness.config import HarnessConfig
from harness.db import HarnessDB, utc_now_iso
from harness.discovery import DiscoveryEngine
from harness.examiner import IndependentExaminer
from harness.examiner_isolation import ExaminerVault, ExaminerVerdict
from harness.git_ops import HarnessGitManager
from harness.ledger import LedgerRecorder
from harness.mold import Mold
from harness.products.halden_trail import HaldenTrailApp
from harness.router import StageRouter
from harness.runtime_manager import BlueGreenRuntimeManager, DeliveryHandler
from harness.world_client import WorldClient


def slugify_product_id(client_name: str, order_id: str) -> str:
    slug = "".join(c.lower() if c.isalnum() else "-" for c in client_name).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    if not slug:
        slug = f"product-{order_id[:8]}"
    return slug[:40]


ServiceCallerFactory = Callable[[dict[str, Any]], Callable[[str, dict[str, Any]], Awaitable[Any]]]


class OrderPipeline:
    """Executes orders end-to-end in the background with ledger, checks, git, and blue-green deploy."""

    def __init__(
        self,
        *,
        config: HarnessConfig,
        db: HarnessDB,
        ledger: LedgerRecorder,
        budget_guard: BudgetGuard,
        router: StageRouter,
        examiner_vault: ExaminerVault,
        git_manager: HarnessGitManager,
        runtime_manager: BlueGreenRuntimeManager,
        service_caller_factory: ServiceCallerFactory | None = None,
        health_check_override: Callable[[str, str], Awaitable[bool]] | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.ledger = ledger
        self.budget_guard = budget_guard
        self.router = router
        self.examiner_vault = examiner_vault
        self.examiner = IndependentExaminer(examiner_vault)
        self.git_manager = git_manager
        self.runtime_manager = runtime_manager
        self.service_caller_factory = service_caller_factory
        self.health_check_override = health_check_override
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def enqueue(self, order: dict[str, Any]) -> None:
        order_id = order["order_id"]
        if order_id in self._tasks and not self._tasks[order_id].done():
            return
        self._tasks[order_id] = asyncio.create_task(self.run_order(order))

    async def wait_for(self, order_id: str, timeout: float = 30.0) -> None:
        task = self._tasks.get(order_id)
        if task is not None:
            await asyncio.wait_for(task, timeout=timeout)

    def rehydrate_existing_releases(self) -> None:
        """Re-attach live and prior slots from SQLite on server/container startup."""
        orders_by_id = {}
        for rel in self.db.list_releases():
            order = orders_by_id.get(rel["order_id"]) or self.db.get_order(rel["order_id"])
            if order is None:
                continue
            orders_by_id[rel["order_id"]] = order
            product_id = rel["product_id"]
            version = rel["version"]
            mold_path = self.config.workdir / "products" / product_id / "mold.json"
            mold = json.loads(mold_path.read_text(encoding="utf-8")) if mold_path.exists() else {"product_id": product_id, "version": version}
            world_client = self._build_world_client(order["world"] or {}, product_id, rel["run_id"])
            handler = self._build_delivery_handler(product_id, version, order, world_client)
            self.runtime_manager.rehydrate_slot(
                product_id=product_id,
                version=version,
                commit_sha=rel["commit_sha"],
                repo_url=rel["repo_url"],
                mold=mold,
                handler=handler,
                is_live=bool(rel["is_live"]),
            )

    async def run_order(self, order: dict[str, Any]) -> None:
        order_id = order["order_id"]
        run_id = order["run_id"]
        product_id = order["product_id"]
        kind = order["kind"]
        client_name = order["client_name"]
        world_cfg = order["world"] or {}

        self.budget_guard.initialize_run(run_id, self.config.budget_usd)

        try:
            existing_releases = self.db.list_releases(product_id=product_id)
            version = f"v{len(existing_releases) + 1}"

            # Stage 1: Discovery
            self.budget_guard.ensure_active(run_id)
            self.db.update_order_status(
                order_id, state="discovering", stage="discover", note="Discovering stakeholder requirements"
            )
            t0 = time.perf_counter()
            discover_route = self.router.route_stage(stage="discover")
            world_client = self._build_world_client(world_cfg, product_id, run_id)
            brief, qa_count, mold = await self._run_discovery(
                world_client=world_client,
                order=order,
                version=version,
            )
            self.ledger.record_stage(
                run_id=run_id,
                order_id=order_id,
                product_id=product_id,
                stage="discover",
                harness=discover_route.harness,
                model=discover_route.model.model_id,
                cost_usd=0.0,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
                outcome="ok",
                metadata={"questions_asked": qa_count, "has_world_url": bool(world_cfg.get("mcp_url"))},
            )

            # Stage 2: Build / Mold + Harness-owned repo commit
            self.budget_guard.ensure_active(run_id)
            self.db.update_order_status(
                order_id, state="building", stage="implement", note="Synthesizing versioned mold and deterministic app"
            )
            t1 = time.perf_counter()
            mold_dict = mold.to_dict()

            repo_dir, _ = self.git_manager.ensure_product_repo(product_id, client_name)
            self.examiner_vault.assert_builder_isolated(repo_dir)
            mold.write_to_repo(repo_dir)
            self._write_product_files(repo_dir, product_id, version, order)

            build_route = self.router.route_stage(stage="implement", is_sensitive=True)
            is_friday = self._is_friday_scenario(client_name, order)
            commit_rec = self.git_manager.commit_and_push_release(
                product_id=product_id,
                client_name=client_name,
                run_id=run_id,
                order_id=order_id,
                version=version,
                issue_title=f"[{version}] {kind}: {client_name}",
                issue_body=f"Order `{order_id}` in run `{run_id}`.\n\nRequest:\n{order['request_text']}",
                commit_summary=f"Build {product_id} {version}",
                is_friday_scenario=is_friday,
            )
            self.ledger.record_stage(
                run_id=run_id,
                order_id=order_id,
                product_id=product_id,
                stage="implement",
                harness=build_route.harness,
                model=build_route.model.model_id,
                cost_usd=0.0,
                duration_ms=(time.perf_counter() - t1) * 1000.0,
                outcome="ok",
                commit_sha=commit_rec.commit_sha,
                metadata={"issue_number": commit_rec.issue_number},
            )

            # Stage 3: Independent Examiner & Z3 Gate (isolated from builders)
            self.budget_guard.ensure_active(run_id)
            self.db.update_order_status(
                order_id, state="testing", stage="examine_and_gate", note="Running isolated holdout checks, Z3, and mutations"
            )
            t2 = time.perf_counter()
            examine_route = self.router.route_stage(
                stage="examine", is_sensitive=True, builder_model_id=build_route.model.model_id
            )
            verdict, _mutations = self.examiner.examine(
                product_id=product_id,
                version=version,
                builder_workdir=repo_dir,
            )
            if not verdict.passed:
                sanitized = self.examiner_vault.sanitize_for_builder(verdict)
                raise RuntimeError(f"Gate blocked release {version}: {sanitized}")
            self.ledger.record_stage(
                run_id=run_id,
                order_id=order_id,
                product_id=product_id,
                stage="examine_and_gate",
                harness=examine_route.harness,
                model=examine_route.model.model_id,
                cost_usd=0.0,
                duration_ms=(time.perf_counter() - t2) * 1000.0,
                outcome="passed",
                commit_sha=commit_rec.commit_sha,
                metadata={
                    "total_checks": verdict.total_checks,
                    "money_check_repeats": verdict.money_check_repeats,
                    "mutation_caught": f"{verdict.mutation_caught_count}/{verdict.mutation_total_count}",
                },
            )

            # Stage 4: Blue-Green Deployment & Sim Hours Callback
            self.budget_guard.ensure_active(run_id)
            self.db.update_order_status(
                order_id, state="deploying", stage="deploy", note=f"Starting {version} and checking health"
            )
            t3 = time.perf_counter()
            deploy_route = self.router.route_stage(stage="deploy")
            handler = self._build_delivery_handler(product_id, version, order, world_client)

            hc_fn = None
            if self.health_check_override is not None:
                async def _hc() -> bool:
                    return await self.health_check_override(product_id, version)
                hc_fn = _hc

            await self.runtime_manager.deploy_candidate(
                product_id=product_id,
                version=version,
                commit_sha=commit_rec.commit_sha,
                repo_url=commit_rec.repo_url,
                mold=mold_dict,
                handler=handler,
                health_check_fn=hc_fn,
            )
            release_obj = {
                "product_id": product_id,
                "version": version,
                "repo_url": commit_rec.repo_url,
                "commit_sha": commit_rec.commit_sha,
                "notes": f"Automated verified release ({kind}) for run {run_id}",
            }
            self.db.record_release(
                product_id=product_id,
                run_id=run_id,
                order_id=order_id,
                version=version,
                commit_sha=commit_rec.commit_sha,
                repo_url=commit_rec.repo_url,
                make_live=True,
                notes=release_obj["notes"],
            )
            self._append_releases_md(release_obj, run_id)

            if world_client is not None:
                if kind == "change":
                    await world_client.report_change_live(order_id, version, commit_rec.commit_sha)
                else:
                    await world_client.mark_build_complete(order_id, release_obj)

            self.ledger.record_stage(
                run_id=run_id,
                order_id=order_id,
                product_id=product_id,
                stage="deploy",
                harness=deploy_route.harness,
                model=deploy_route.model.model_id,
                cost_usd=0.0,
                duration_ms=(time.perf_counter() - t3) * 1000.0,
                outcome="live",
                commit_sha=commit_rec.commit_sha,
            )
            self.db.update_order_status(
                order_id,
                state="live",
                stage="live",
                note=f"Version {version} is live and serving traffic",
                release=release_obj,
            )
        except Exception as exc:
            self.db.update_order_status(
                order_id, state="failed", stage="failed", note=str(exc)
            )
            self.ledger.record_stage(
                run_id=run_id,
                order_id=order_id,
                product_id=product_id,
                stage="pipeline_error",
                harness="python-verified-harness",
                model="deterministic",
                cost_usd=0.0,
                duration_ms=0.0,
                outcome="failed",
                metadata={"error": str(exc)},
            )

    def _build_world_client(
        self, world_cfg: dict[str, Any], product_id: str, run_id: str
    ) -> WorldClient | None:
        mcp_url = str(world_cfg.get("mcp_url", "")).strip()
        factory_token = str(world_cfg.get("factory_token", "")).strip()
        app_token = str(world_cfg.get("app_token", "")).strip()
        if not mcp_url or not factory_token:
            return None
        return WorldClient(
            mcp_url=mcp_url,
            factory_token=factory_token,
            app_token=app_token,
            conversations_dir=self.config.conversations_dir,
            product_id=product_id,
            run_id=run_id,
        )

    async def _run_discovery(
        self,
        *,
        world_client: WorldClient | None,
        order: dict[str, Any],
        version: str,
    ) -> tuple[dict[str, Any], int, Mold]:
        engine = DiscoveryEngine(
            self.config.conversations_dir, order["product_id"], order["run_id"]
        )
        if world_client is None:
            async def _offline_brief() -> dict[str, Any]:
                return {"request_text": order["request_text"], "people": [], "mode": "offline"}

            async def _offline_ask(person_id: str, question: str) -> str:
                return ""

            brief, transcript, mold = await engine.discover(
                brief_fn=_offline_brief,
                ask_fn=_offline_ask,
                request_text=order["request_text"],
                client_name=order["client_name"],
                virtual_now=order["virtual_now"],
                policy_version=version,
                change_text=order["request_text"] if order["kind"] == "change" else None,
            )
            return brief, len(transcript), mold

        try:
            brief, transcript, mold = await engine.discover(
                brief_fn=world_client.world_brief,
                ask_fn=world_client.world_ask,
                request_text=order["request_text"],
                client_name=order["client_name"],
                virtual_now=order["virtual_now"],
                policy_version=version,
                change_text=order["request_text"] if order["kind"] == "change" else None,
            )
            return brief, len(transcript), mold
        except Exception as exc:
            async def _fallback_brief() -> dict[str, Any]:
                return {"request_text": order["request_text"], "people": [], "discovery_warning": str(exc)}

            async def _noop_ask(p: str, q: str) -> str:
                return ""

            brief, transcript, mold = await engine.discover(
                brief_fn=_fallback_brief,
                ask_fn=_noop_ask,
                request_text=order["request_text"],
                client_name=order["client_name"],
                virtual_now=order["virtual_now"],
                policy_version=version,
            )
            return brief, len(transcript), mold

    @staticmethod
    def _is_friday_scenario(client_name: str, order: dict[str, Any]) -> bool:
        haystack = f"{client_name} {order.get('product_id', '')}".lower()
        return "friday" in haystack

    @staticmethod
    def _write_product_files(
        repo_dir: Path,
        product_id: str,
        version: str,
        order: dict[str, Any],
    ) -> None:
        app_stub = repo_dir / "app.py"
        app_stub.write_text(
            f'"""Generated product runtime for {product_id} ({version})."""\n'
            "from harness.products.halden_trail import evaluate_halden_trail, extract_customer_signals, PolicyConfig\n"
            f'VERSION = "{version}"\n'
            f'ORDER_ID = "{order["order_id"]}"\n'
            "POLICY = PolicyConfig.for_version(VERSION)\n",
            encoding="utf-8",
        )

    def _build_delivery_handler(
        self,
        product_id: str,
        version: str,
        order: dict[str, Any],
        world_client: WorldClient | None,
    ) -> DeliveryHandler:
        if self.service_caller_factory is not None:
            caller = self.service_caller_factory(order)
            app = HaldenTrailApp(
                db=self.db,
                product_id=product_id,
                policy_version=version,
                call_service=caller,
            )
            return app.handle_delivery

        if world_client is not None:
            async def _live_call(tool: str, args: dict[str, Any]) -> Any:
                return await world_client.call_tool(tool, args, use_app_token=True)

            app = HaldenTrailApp(
                db=self.db,
                product_id=product_id,
                policy_version=version,
                call_service=_live_call,
            )
            return app.handle_delivery

        async def _offline_handle(ctx: dict[str, Any]) -> dict[str, Any]:
            kind = ctx["kind"]
            ver = ctx["version"]
            request_id = ctx["request_id"]
            payload = ctx["payload"]
            biz_key = f"{ctx['product_id']}:{kind}:{payload.get('event_id') or payload.get('ticket_id') or request_id}"
            stored, claimed = self.db.claim_business_operation(
                idempotency_key=biz_key,
                product_id=ctx["product_id"],
                operation=kind,
                request_id=request_id,
                response={"status": "handled", "summary": f"{kind} processed by {ver}"},
            )
            if not claimed:
                return {
                    "status": stored.get("status", "handled"),
                    "summary": f"Idempotent no-op for {biz_key} (served by {ver})",
                }
            return stored

        return _offline_handle

    def _append_releases_md(self, release_obj: dict[str, Any], run_id: str) -> None:
        releases_path = self.config.repo_root / "RELEASES.md"
        if not releases_path.exists():
            releases_path.write_text(
                "# Releases\n\n| Product | Version | Commit | Time (UTC) | Run ID | Repo URL |\n|---|---|---|---|---|---|\n",
                encoding="utf-8",
            )
        line = (
            f"| {release_obj['product_id']} | {release_obj['version']} | "
            f"`{release_obj['commit_sha']}` | {utc_now_iso()} | `{run_id}` | "
            f"{release_obj['repo_url']} |\n"
        )
        with releases_path.open("a", encoding="utf-8") as fh:
            fh.write(line)
