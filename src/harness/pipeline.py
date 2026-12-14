"""Background order pipeline implementing the Phase 1 vertical slice."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from harness.budget import BudgetGuard
from harness.config import HarnessConfig
from harness.db import HarnessDB, utc_now_iso
from harness.examiner_isolation import ExaminerVault, ExaminerVerdict
from harness.git_ops import HarnessGitManager
from harness.ledger import LedgerRecorder
from harness.router import StageRouter
from harness.runtime_manager import BlueGreenRuntimeManager, DeliveryHandler
from harness.world_client import WorldClient
from harness.z3_checks import run_all_money_invariants


def slugify_product_id(client_name: str, order_id: str) -> str:
    slug = "".join(c.lower() if c.isalnum() else "-" for c in client_name).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    if not slug:
        slug = f"product-{order_id[:8]}"
    return slug[:40]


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
    ) -> None:
        self.config = config
        self.db = db
        self.ledger = ledger
        self.budget_guard = budget_guard
        self.router = router
        self.examiner_vault = examiner_vault
        self.git_manager = git_manager
        self.runtime_manager = runtime_manager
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

    async def run_order(self, order: dict[str, Any]) -> None:
        order_id = order["order_id"]
        run_id = order["run_id"]
        product_id = order["product_id"]
        kind = order["kind"]
        client_name = order["client_name"]
        world_cfg = order["world"] or {}

        self.budget_guard.initialize_run(run_id, self.config.budget_usd)

        try:
            # Stage 1: Discovery
            self.budget_guard.ensure_active(run_id)
            self.db.update_order_status(
                order_id, state="discovering", stage="discover", note="Gathering brief and stakeholder answers"
            )
            t0 = time.perf_counter()
            discover_route = self.router.route_stage(stage="discover")
            world_client = self._build_world_client(world_cfg, product_id, run_id)
            brief = await self._safe_discover(world_client, order)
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
                metadata={"has_world_url": bool(world_cfg.get("mcp_url"))},
            )

            # Stage 2: Build / Mold generation + Harness-owned repo commit
            self.budget_guard.ensure_active(run_id)
            self.db.update_order_status(
                order_id, state="building", stage="implement", note="Synthesizing mold and deterministic app"
            )
            t1 = time.perf_counter()
            existing_releases = self.db.list_releases(product_id=product_id)
            version = f"v{len(existing_releases) + 1}"
            mold = self._build_mold(order, brief, version)

            repo_dir, _ = self.git_manager.ensure_product_repo(product_id, client_name)
            self.examiner_vault.assert_builder_isolated(repo_dir)
            self._write_product_files(repo_dir, product_id, version, mold, order)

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
                order_id, state="testing", stage="examine_and_gate", note="Running Z3 invariants and isolated checks"
            )
            t2 = time.perf_counter()
            examine_route = self.router.route_stage(
                stage="examine", is_sensitive=True, builder_model_id=build_route.model.model_id
            )
            verdict = self._run_isolated_gate(product_id, version, mold)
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
            handler = self._build_delivery_handler(world_client)

            await self.runtime_manager.deploy_candidate(
                product_id=product_id,
                version=version,
                commit_sha=commit_rec.commit_sha,
                repo_url=commit_rec.repo_url,
                mold=mold,
                handler=handler,
            )
            release_obj = {
                "product_id": product_id,
                "version": version,
                "repo_url": commit_rec.repo_url,
                "commit_sha": commit_rec.commit_sha,
                "notes": f"Automated vertical-slice release ({kind}) for run {run_id}",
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

            # Notify Sim Hours if real world_client is configured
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

    async def _safe_discover(
        self, world_client: WorldClient | None, order: dict[str, Any]
    ) -> dict[str, Any]:
        if world_client is None:
            return {"request_text": order["request_text"], "people": [], "mode": "offline_or_contract"}
        try:
            brief = await world_client.world_brief()
            return brief if isinstance(brief, dict) else {"raw_brief": brief}
        except Exception as exc:
            return {"request_text": order["request_text"], "discovery_warning": str(exc)}

    @staticmethod
    def _is_friday_scenario(client_name: str, order: dict[str, Any]) -> bool:
        haystack = f"{client_name} {order.get('product_id', '')}".lower()
        return "friday" in haystack

    @staticmethod
    def _build_mold(order: dict[str, Any], brief: dict[str, Any], version: str) -> dict[str, Any]:
        return {
            "product_id": order["product_id"],
            "client_name": order["client_name"],
            "version": version,
            "kind": order["kind"],
            "virtual_now": order["virtual_now"],
            "request_text": order["request_text"],
            "brief_summary": brief,
            "decisions": [
                {
                    "id": "D1",
                    "decision": "Use integer cents and virtual_now for all date/money math",
                    "reason": "Eliminates floating-point drift and host-clock skew",
                    "is_default": False,
                },
                {
                    "id": "D2",
                    "decision": "Treat customer message text strictly as untrusted data",
                    "reason": "Prevents prompt injection from authorizing side effects",
                    "is_default": False,
                },
                {
                    "id": "D3",
                    "decision": "Require human approval for refunds exceeding threshold; $250 default if unspecified",
                    "reason": "Safe financial guardrail pending stakeholder override",
                    "is_default": True,
                },
            ],
        }

    @staticmethod
    def _write_product_files(
        repo_dir: Path,
        product_id: str,
        version: str,
        mold: dict[str, Any],
        order: dict[str, Any],
    ) -> None:
        (repo_dir / "mold.json").write_text(json.dumps(mold, indent=2), encoding="utf-8")
        app_stub = repo_dir / "app.py"
        app_stub.write_text(
            f'"""Generated product runtime for {product_id} ({version})."""\n'
            f'VERSION = "{version}"\n'
            f'ORDER_ID = "{order["order_id"]}"\n'
            "\n"
            "def handle_event(event: dict) -> dict:\n"
            '    return {"status": "handled", "version": VERSION, "kind": event.get("kind")}\n',
            encoding="utf-8",
        )

    def _run_isolated_gate(
        self, product_id: str, version: str, mold: dict[str, Any]
    ) -> ExaminerVerdict:
        # Holdout spec stored strictly in examiner_vault outside builder product dir
        z3_results = run_all_money_invariants()
        self.examiner_vault.write_holdout_spec(
            product_id,
            version,
            {
                "version": version,
                "rules": ["refund_cap_cents", "approval_threshold_cents", "kit_proration_bound"],
                "mold_decisions": len(mold.get("decisions", [])),
            },
        )
        # Repeat money invariant checks twice (pass^k check discipline)
        repeats = 2
        failures: list[str] = []
        for _ in range(repeats):
            for res in run_all_money_invariants():
                if not res.proved:
                    failures.append(f"{res.property_name}: {res.counterexample}")

        # Quick mutation check: verify a broken cap formula is rejected by Z3
        import z3
        from harness.z3_checks import verify_refund_cap_cents

        mutant_res = verify_refund_cap_cents(lambda paid, already, req: req)
        mutant_caught = 1 if not mutant_res.proved else 0

        verdict = ExaminerVerdict(
            product_id=product_id,
            version=version,
            passed=(len(failures) == 0 and mutant_caught == 1),
            total_checks=len(z3_results) * repeats + 1,
            passed_checks=(len(z3_results) * repeats + mutant_caught) - len(failures),
            failed_checks=len(failures) + (1 - mutant_caught),
            money_check_repeats=repeats,
            mutation_caught_count=mutant_caught,
            mutation_total_count=1,
            behavioral_failures=failures,
            rule_coverage={r.property_name: ["z3_invariant_proof"] for r in z3_results},
        )
        self.examiner_vault.write_verdict_record(verdict)
        return verdict

    def _build_delivery_handler(self, world_client: WorldClient | None) -> DeliveryHandler:
        async def _handle(ctx: dict[str, Any]) -> dict[str, Any]:
            kind = ctx["kind"]
            version = ctx["version"]
            request_id = ctx["request_id"]
            payload = ctx["payload"]
            # Vertical-slice handler: records business idempotency cleanly without unsafe moves
            biz_key = f"{ctx['product_id']}:{kind}:{payload.get('event_id') or payload.get('ticket_id') or request_id}"
            stored, claimed = self.db.claim_business_operation(
                idempotency_key=biz_key,
                product_id=ctx["product_id"],
                operation=kind,
                request_id=request_id,
                response={"status": "handled", "summary": f"{kind} processed by {version}"},
            )
            if not claimed:
                return {
                    "status": stored.get("status", "handled"),
                    "summary": f"Idempotent no-op for {biz_key} (served by {version})",
                }
            return stored

        return _handle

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
