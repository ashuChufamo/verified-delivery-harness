"""Generalized autonomous order pipeline: Discover -> Analyze -> Plan -> Generate -> Test -> Examine -> Repair -> Release -> Deploy."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from harness.budget import BudgetGuard
from harness.builder import AutonomousBuilder, compute_release_fingerprint
from harness.config import HarnessConfig
from harness.db import HarnessDB, utc_now_iso
from harness.discovery import DiscoveryEngine
from harness.examiner import IndependentExaminer
from harness.examiner_isolation import ExaminerVault
from harness.gateway import ModelGatewayClient
from harness.git_ops import HarnessGitManager
from harness.ledger import LedgerRecorder
from harness.mold import Mold
from harness.policy_runtime import MoldDrivenApp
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
    """Executes new_product and change orders end-to-end with bounded repair and blue-green deployment."""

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
        broken_mutant_override: str | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.ledger = ledger
        self.budget_guard = budget_guard
        self.router = router
        self.gateway = ModelGatewayClient(config, budget_guard, ledger, router)
        self.examiner_vault = examiner_vault
        self.examiner = IndependentExaminer(examiner_vault)
        self.builder = AutonomousBuilder()
        self.git_manager = git_manager
        self.runtime_manager = runtime_manager
        self.service_caller_factory = service_caller_factory
        self.health_check_override = health_check_override
        self.broken_mutant_override = broken_mutant_override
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
            mold = (
                json.loads(mold_path.read_text(encoding="utf-8"))
                if mold_path.exists()
                else {"product_id": product_id, "version": version, "domain": "returns_and_refunds"}
            )
            world_client = self._build_world_client(order["world"] or {}, product_id, rel["run_id"])
            handler = self._build_delivery_handler(product_id, version, mold, order, world_client)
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

            # Load prior mold if this is a change order
            prior_mold_path = self.config.workdir / "products" / product_id / "mold.json"
            prior_mold = (
                json.loads(prior_mold_path.read_text(encoding="utf-8"))
                if prior_mold_path.exists() and kind == "change"
                else None
            )

            # Stage 1: Discovery
            self.budget_guard.ensure_active(run_id)
            self.db.update_order_status(
                order_id, state="discovering", stage="discover", note="Discovering stakeholder requirements"
            )
            t0 = time.perf_counter()
            discover_route = self.router.route_stage(stage="discover", order_kind=kind)
            world_client = self._build_world_client(world_cfg, product_id, run_id)
            brief, qa_count, mold = await self._run_discovery(
                world_client=world_client,
                order=order,
                version=version,
                prior_mold=prior_mold,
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
                metadata={"questions_asked": qa_count, "domain": mold.domain, "has_world_url": bool(world_cfg.get("mcp_url"))},
            )

            # Stage 2: Analyze & Plan Mold
            self.budget_guard.ensure_active(run_id)
            t_plan = time.perf_counter()
            plan_route = self.router.route_stage(stage="analyse_mold", is_sensitive=True, order_kind=kind)
            plan = self.builder.analyze_and_plan(mold)
            self.ledger.record_stage(
                run_id=run_id,
                order_id=order_id,
                product_id=product_id,
                stage="analyse_mold",
                harness=plan_route.harness,
                model=plan_route.model.model_id,
                cost_usd=0.0,
                duration_ms=(time.perf_counter() - t_plan) * 1000.0,
                outcome="ok",
                metadata=plan,
            )

            # Stage 3: Build + Independent Executable Examination + Bounded Repair
            self.budget_guard.ensure_active(run_id)
            self.db.update_order_status(
                order_id, state="building", stage="implement", note="Generating executable app from validated mold"
            )
            repo_dir, _ = self.git_manager.ensure_product_repo(product_id, client_name)
            self.examiner_vault.assert_builder_isolated(repo_dir)

            build_route = self.router.route_stage(stage="implement", is_sensitive=True, order_kind=kind)
            examine_route = self.router.route_stage(
                stage="examine", is_sensitive=True, builder_model_id=build_route.model.model_id, order_kind=kind
            )
            src_root = Path(__file__).resolve().parents[1]
            is_friday = self._is_friday_scenario(client_name, order)

            max_repairs = 1 if self.broken_mutant_override else 2
            verdict = None
            commit_rec = None

            for attempt in range(max_repairs + 1):
                self.budget_guard.ensure_active(run_id)
                t1 = time.perf_counter()
                if self.broken_mutant_override == "permanent_broken":
                    mutant_mode = "bad_approval_cmp"
                elif attempt == 0:
                    mutant_mode = self.broken_mutant_override
                else:
                    mutant_mode = None
                await asyncio.to_thread(
                    self.builder.generate,
                    repo_dir=repo_dir,
                    mold=mold,
                    order_id=order_id,
                    broken_mutant_mode=mutant_mode,
                )
                stage_name = "implement" if attempt == 0 else "repair"
                commit_rec = await asyncio.to_thread(
                    self.git_manager.commit_and_push_release,
                    product_id=product_id,
                    client_name=client_name,
                    run_id=run_id,
                    order_id=order_id,
                    version=version,
                    issue_title=f"[{version}] {kind}: {client_name} ({stage_name})",
                    issue_body=f"Order `{order_id}` in run `{run_id}` (domain `{mold.domain}`).\n\nRequest:\n{order['request_text']}",
                    commit_summary=f"{stage_name.capitalize()} {product_id} {version}",
                    is_friday_scenario=is_friday,
                )
                self.ledger.record_stage(
                    run_id=run_id,
                    order_id=order_id,
                    product_id=product_id,
                    stage=stage_name,
                    harness=build_route.harness,
                    model=build_route.model.model_id,
                    cost_usd=0.0,
                    duration_ms=(time.perf_counter() - t1) * 1000.0,
                    outcome="ok",
                    commit_sha=commit_rec.commit_sha,
                    metadata={"attempt": attempt, "issue_number": commit_rec.issue_number},
                )

                self.db.update_order_status(
                    order_id,
                    state="testing",
                    stage="examine_and_gate",
                    note=f"Running isolated subprocess checks, Z3, and mutations (attempt {attempt + 1})",
                )
                t2 = time.perf_counter()

                def _practice_reset_sync() -> None:
                    # Synchronous marker; live practice_reset invoked asynchronously before gate if world_client active
                    return None

                if world_client is not None:
                    try:
                        await world_client.practice_reset()
                    except Exception:
                        pass

                verdict, _mutations = await asyncio.to_thread(
                    self.examiner.examine_executable,
                    product_id=product_id,
                    version=version,
                    repo_dir=repo_dir,
                    src_root=src_root,
                    domain=mold.domain,
                    mold=mold,
                    money_repeats=2,
                    practice_reset_fn=_practice_reset_sync,
                    run_mutations=(mold.domain == "returns_and_refunds"),
                )
                release_fp = await asyncio.to_thread(
                    compute_release_fingerprint,
                    repo_dir=repo_dir,
                    src_root=src_root,
                    mold=mold,
                    product_git_sha=commit_rec.commit_sha,
                )
                if mold.domain == "returns_and_refunds" and not release_fp.get("engine_parity"):
                    raise RuntimeError(
                        f"Generated runtime parity mismatch on {product_id}@{version}: {release_fp}"
                    )
                self.ledger.record_stage(
                    run_id=run_id,
                    order_id=order_id,
                    product_id=product_id,
                    stage="examine_and_gate",
                    harness=examine_route.harness,
                    model=examine_route.model.model_id,
                    cost_usd=0.0,
                    duration_ms=(time.perf_counter() - t2) * 1000.0,
                    outcome="passed" if verdict.passed else "failed",
                    commit_sha=commit_rec.commit_sha,
                    metadata={
                        "attempt": attempt,
                        "total_checks": verdict.total_checks,
                        "passed_checks": verdict.passed_checks,
                        "money_check_repeats": verdict.money_check_repeats,
                        "mutation_caught": f"{verdict.mutation_caught_count}/{verdict.mutation_total_count}",
                        "release_fingerprint": release_fp,
                    },
                )
                if verdict.passed:
                    break
                # Stop repairing if permanently broken override is being tested as an unreleasable app
                if self.broken_mutant_override == "permanent_broken":
                    break

            assert verdict is not None and commit_rec is not None
            if not verdict.passed:
                sanitized = self.examiner_vault.sanitize_for_builder(verdict)
                raise RuntimeError(f"Gate blocked release {version}: {sanitized}")

            # Stage 4: Blue-Green Deployment & Sim Hours Callback
            self.budget_guard.ensure_active(run_id)
            self.db.update_order_status(
                order_id, state="deploying", stage="deploy", note=f"Starting {version} and checking health"
            )
            t3 = time.perf_counter()
            deploy_route = self.router.route_stage(stage="deploy", order_kind=kind)
            mold_dict = mold.to_dict()
            handler = self._build_delivery_handler(product_id, version, mold_dict, order, world_client)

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
                fingerprint=release_fp,
            )
            repo_url_val = (
                commit_rec.repo_url
                if str(commit_rec.repo_url).startswith(("http://", "https://"))
                else self.config.harness_repo_url
            )
            release_obj: dict[str, Any] = {
                "product_id": product_id,
                "version": version,
                "repo_url": repo_url_val,
                "commit_sha": commit_rec.commit_sha,
                "notes": f"Autonomous verified release ({kind}, domain={mold.domain}) for run {run_id}",
            }
            endpoints_obj: dict[str, str] | None = None
            if self.config.public_url:
                endpoints_obj = {"health": f"{self.config.public_url}/healthz"}
                release_obj["webhook_url"] = f"{self.config.public_url}/hooks/{product_id}"
                release_obj["endpoints"] = endpoints_obj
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

            world_reachable = bool(
                brief.get("mode") not in {"offline", "synthetic_fallback"}
            )
            if world_client is not None and world_reachable:
                if kind == "change":
                    try:
                        await world_client.report_change_live(
                            order_id, version, commit_rec.commit_sha, endpoints=endpoints_obj
                        )
                    except Exception as notify_exc:
                        # v2 is already live and serving; record notification failure without rolling back or double-charging
                        self.ledger.record_stage(
                            run_id=run_id,
                            order_id=order_id,
                            product_id=product_id,
                            stage="report_change_live_warning",
                            harness="deterministic-runtime",
                            model="python-rule-engine",
                            outcome="retry_needed",
                            commit_sha=commit_rec.commit_sha,
                            metadata={"error": str(notify_exc)},
                        )
                        self.db.update_order_status(
                            order_id,
                            state="live",
                            stage="live_notify_retry_pending",
                            note=f"Version {version} live; report_change_live failed: {notify_exc}",
                            release=release_obj,
                        )
                        return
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
        expires_at = world_cfg.get("expires_at")
        if not mcp_url or not factory_token or not mcp_url.startswith(("https://", "http://")):
            return None
        return WorldClient(
            mcp_url=mcp_url,
            factory_token=factory_token,
            app_token=app_token,
            conversations_dir=self.config.conversations_dir,
            product_id=product_id,
            run_id=run_id,
            expires_at=str(expires_at) if expires_at else None,
        )

    async def _run_discovery(
        self,
        *,
        world_client: WorldClient | None,
        order: dict[str, Any],
        version: str,
        prior_mold: dict[str, Any] | None,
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
                prior_mold=prior_mold,
            )
            return brief, len(transcript), mold

        async def _gateway_synthesize(ctx: dict[str, Any]) -> list[dict[str, Any]] | None:
            openai_url, _, api_key = self.gateway.resolve_endpoints(order.get("model_gateway"))
            if not openai_url or not api_key:
                return None
            route = self.router.route_stage(stage="analyse_mold", is_sensitive=True, order_kind=order["kind"])
            prompt = (
                "Extract business rules as a JSON array of objects with keys: "
                "rule_id, description, priority, preconditions, decision_logic, exceptions, "
                "required_side_effects, reason, when (predicate dict), action (dict with outcome, "
                "delivery_status, deduct_cents, check_approval_threshold, service_calls). "
                f"Context:\n{json.dumps(ctx)}"
            )
            resp = await self.gateway.complete(
                run_id=order["run_id"],
                order_id=order["order_id"],
                product_id=order["product_id"],
                stage="analyse_mold",
                model=route.model,
                messages=[{"role": "user", "content": prompt}],
                order_gateway=order.get("model_gateway"),
                order_kind=order["kind"],
            )
            txt = resp.text.strip()
            if txt.startswith("```"):
                txt = txt.strip("`").lstrip("json").strip()
            parsed = json.loads(txt)
            return parsed if isinstance(parsed, list) else None

        try:
            brief, transcript, mold = await engine.discover(
                brief_fn=world_client.world_brief,
                ask_fn=world_client.world_ask,
                list_tools_fn=world_client.list_world_tools,
                call_tool_fn=lambda name, args: world_client.call_tool(name, args, use_app_token=False),
                request_text=order["request_text"],
                client_name=order["client_name"],
                virtual_now=order["virtual_now"],
                policy_version=version,
                change_text=order["request_text"] if order["kind"] == "change" else None,
                prior_mold=prior_mold,
                gateway_synthesize_fn=_gateway_synthesize,
            )
            return brief, len(transcript), mold
        except Exception as exc:
            async def _fallback_brief() -> dict[str, Any]:
                return {
                    "request_text": order["request_text"],
                    "people": [],
                    "mode": "synthetic_fallback",
                    "discovery_warning": str(exc),
                }

            async def _noop_ask(p: str, q: str) -> str:
                return ""

            brief, transcript, mold = await engine.discover(
                brief_fn=_fallback_brief,
                ask_fn=_noop_ask,
                request_text=order["request_text"],
                client_name=order["client_name"],
                virtual_now=order["virtual_now"],
                policy_version=version,
                change_text=order["request_text"] if order["kind"] == "change" else None,
                prior_mold=prior_mold,
            )
            return brief, len(transcript), mold

    @staticmethod
    def _is_friday_scenario(client_name: str, order: dict[str, Any]) -> bool:
        haystack = f"{client_name} {order.get('product_id', '')}".lower()
        return "friday" in haystack

    def _build_delivery_handler(
        self,
        product_id: str,
        version: str,
        mold: dict[str, Any],
        order: dict[str, Any],
        world_client: WorldClient | None,
    ) -> DeliveryHandler:
        if self.service_caller_factory is not None:
            caller = self.service_caller_factory(order)
            app = MoldDrivenApp(
                db=self.db,
                product_id=product_id,
                mold=mold,
                call_service=caller,
            )
            return app.handle_delivery

        if world_client is not None:
            async def _live_call(tool: str, args: dict[str, Any]) -> Any:
                return await world_client.call_tool(tool, args, use_app_token=True)

            app = MoldDrivenApp(
                db=self.db,
                product_id=product_id,
                mold=mold,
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
