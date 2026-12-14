"""Controlled Cost & Routing Experiment (Item 8).

Compares 4 strategies on an identical 40-ticket Halden Trail workload using a
local metered OpenAI-compatible mock gateway and documented model pricing:
1. Single-model baseline (tier 3 gemini-3.5-flash on every stage + every ticket)
2. Stage-specific routing (tier 1/2/3 per stage + tier 2 per ticket)
3. Deterministic app processing (LLM only for discovery/build, deterministic runtime for deliveries)
4. Model-assisted narrow NLU extraction (tier 1 extraction on ambiguous messages + deterministic policy)

NOTE: Measurements reflect a controlled LOCAL metered mock-gateway simulation,
explicitly distinguished from live Sim Hours model_gateway charges.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from harness.budget import BudgetGuard
from harness.config import HarnessConfig
from harness.db import HarnessDB
from harness.gateway import ModelGatewayClient
from harness.ledger import LedgerRecorder
from harness.products.halden_trail import PolicyConfig, evaluate_halden_trail, extract_customer_signals
from harness.router import DEFAULT_MODELS, StageRouter


def _start_metered_mock_gateway() -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            model_id = body.get("model", "gemini-3.5-flash")
            prompt_text = json.dumps(body.get("messages", []))
            prompt_tokens = max(120, len(prompt_text) // 4)
            completion_tokens = 180 if "extract" not in prompt_text.lower() else 60
            resp = {
                "id": "mock-gw",
                "model": model_id,
                "choices": [{"message": {"content": '{"ok": true}'}}],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                },
            }
            raw = json.dumps(resp).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    h, p = srv.server_address
    return srv, f"http://{h}:{p}/v1"


async def run_benchmark() -> dict[str, Any]:
    srv, gw_url = _start_metered_mock_gateway()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            cfg = HarnessConfig(
                repo_root=tpath,
                host="127.0.0.1",
                port=8000,
                registration_secret="bench",
                signature_max_age_seconds=300,
                allow_unsigned_local=True,
                harness_name="bench",
                harness_version="0.1.0",
                harness_repo_url="local",
                workdir=tpath / "w",
                examiner_dir=tpath / "v",
                db_path=tpath / "w" / "bench.db",
                ledger_dir=tpath / "ledger",
                conversations_dir=tpath / "conv",
                deliveries_dir=tpath / "deliv",
                git_remote="",
                model_openai_base_url=gw_url,
                model_anthropic_base_url="",
                model_api_key="mock-key",
                budget_usd=10.0,
                github_token="",
                github_owner="",
                git_author_name="bot",
                git_author_email="bot@local",
                default_deliver_timeout_seconds=10.0,
            )
            db = HarnessDB(cfg.db_path)
            ledger = LedgerRecorder(db, cfg.ledger_dir)
            budget = BudgetGuard(db, 10.0)
            router = StageRouter()
            gw = ModelGatewayClient(cfg, budget, ledger, router)

            tier1 = next(m for m in DEFAULT_MODELS if m.tier == 1)
            tier2 = next(m for m in DEFAULT_MODELS if m.tier == 2)
            tier3 = next(m for m in DEFAULT_MODELS if m.tier == 3)

            tickets = [
                ("Unused jacket, tags on.", {"delivery_date": "2026-12-01", "price_paid_cents": 18000}),
                ("Arrived cracked, no replacement.", {"delivery_date": "2026-12-10", "price_paid_cents": 4500, "shipping_fee_cents": 695}),
                ("Clearance gloves, changed mind.", {"delivery_date": "2026-12-09", "price_paid_cents": 2000, "final_sale": True}),
                ("Stove flared up and burned my hand.", {"delivery_date": "2026-11-24", "price_paid_cents": 11000}),
            ] * 10  # 40 identical tickets

            results: dict[str, Any] = {}

            # Strategy 1: Single-model baseline (tier 3 for 4 build stages + 1 change + all 40 deliveries)
            run_id = "bench-single-model"
            budget.initialize_run(run_id, 10.0)
            t0 = time.perf_counter()
            for stg in ("discover", "analyse_mold", "implement", "examine"):
                await gw.complete(run_id=run_id, order_id="ord-1", product_id="p1", stage=stg, model=tier3, messages=[{"role": "user", "content": f"Execute {stg}"}])
            await gw.complete(run_id=run_id, order_id="ord-chg", product_id="p1", stage="change_analyse", model=tier3, messages=[{"role": "user", "content": "Change order"}])
            for idx, (msg, _) in enumerate(tickets):
                await gw.complete(run_id=run_id, order_id="ord-1", product_id="p1", stage="deliver_llm", model=tier3, messages=[{"role": "user", "content": msg}])
            ms1 = round((time.perf_counter() - t0) * 1000.0, 2)
            s1 = ledger.summarize_run(run_id)
            results["single_model_baseline"] = {
                "model_calls": s1["entries"], "tokens": s1["total_tokens"],
                "total_cost_usd": s1["total_cost_usd"],
                "cost_per_delivery_usd": round(s1["by_stage"]["deliver_llm"]["cost_usd"] / 40.0, 8),
                "latency_ms": ms1,
            }

            # Strategy 2: Stage-specific routing (tier 1/2/3 per stage + tier 2 per delivery)
            run_id = "bench-stage-routed"
            budget.initialize_run(run_id, 10.0)
            t0 = time.perf_counter()
            for stg, sens in (("discover", False), ("analyse_mold", True), ("implement", True), ("examine", True)):
                dec = router.route_stage(stage=stg, is_sensitive=sens, builder_model_id=tier2.model_id if stg == "examine" else None)
                await gw.complete(run_id=run_id, order_id="ord-1", product_id="p1", stage=stg, model=dec.model, messages=[{"role": "user", "content": f"Execute {stg}"}])
            await gw.complete(run_id=run_id, order_id="ord-chg", product_id="p1", stage="change_analyse", model=tier2, messages=[{"role": "user", "content": "Change order"}])
            for msg, _ in tickets:
                await gw.complete(run_id=run_id, order_id="ord-1", product_id="p1", stage="deliver_llm", model=tier2, messages=[{"role": "user", "content": msg}])
            ms2 = round((time.perf_counter() - t0) * 1000.0, 2)
            s2 = ledger.summarize_run(run_id)
            results["stage_specific_routing"] = {
                "model_calls": s2["entries"], "tokens": s2["total_tokens"],
                "total_cost_usd": s2["total_cost_usd"],
                "cost_per_delivery_usd": round(s2["by_stage"]["deliver_llm"]["cost_usd"] / 40.0, 8),
                "latency_ms": ms2,
            }

            # Strategy 3: Deterministic app processing (LLM for discovery/build/change ONLY, zero LLM per delivery)
            run_id = "bench-deterministic-app"
            budget.initialize_run(run_id, 10.0)
            t0 = time.perf_counter()
            for stg, sens in (("discover", False), ("analyse_mold", True), ("implement", True), ("examine", True)):
                dec = router.route_stage(stage=stg, is_sensitive=sens, builder_model_id=tier2.model_id if stg == "examine" else None)
                await gw.complete(run_id=run_id, order_id="ord-1", product_id="p1", stage=stg, model=dec.model, messages=[{"role": "user", "content": f"Execute {stg}"}])
            await gw.complete(run_id=run_id, order_id="ord-chg", product_id="p1", stage="change_analyse", model=tier2, messages=[{"role": "user", "content": "Change order"}])
            pol = PolicyConfig.for_version("v1")
            ok_count = 0
            for msg, ord_info in tickets:
                ord_obj = {"order_id": "O", "customer_email": "c@e.com", "delivery_date": ord_info["delivery_date"], "shipping_fee_cents": ord_info.get("shipping_fee_cents", 0), "gift": False, "open_dispute": False, "lines": [{"line_id": "L1", "price_paid_cents": ord_info["price_paid_cents"], "final_sale": ord_info.get("final_sale", False), "already_refunded_cents": 0}]}
                d = evaluate_halden_trail(order=ord_obj, customer_returns_90d=0, signals=extract_customer_signals(msg), virtual_now="2026-12-14", policy=pol)
                if d.outcome_kind in {"refund", "decline", "hand_to_person"}:
                    ok_count += 1
            ms3 = round((time.perf_counter() - t0) * 1000.0, 2)
            s3 = ledger.summarize_run(run_id)
            results["deterministic_app"] = {
                "model_calls": s3["entries"], "tokens": s3["total_tokens"],
                "total_cost_usd": s3["total_cost_usd"],
                "cost_per_delivery_usd": 0.0,
                "successful_outcomes": f"{ok_count}/40",
                "latency_ms": ms3,
            }

            # Strategy 4: Model-assisted narrow NLU extraction (tier-1 extraction on ambiguous tickets only: 10/40)
            run_id = "bench-model-assisted-nlu"
            budget.initialize_run(run_id, 10.0)
            t0 = time.perf_counter()
            for stg, sens in (("discover", False), ("analyse_mold", True), ("implement", True), ("examine", True)):
                dec = router.route_stage(stage=stg, is_sensitive=sens, builder_model_id=tier2.model_id if stg == "examine" else None)
                await gw.complete(run_id=run_id, order_id="ord-1", product_id="p1", stage=stg, model=dec.model, messages=[{"role": "user", "content": f"Execute {stg}"}])
            await gw.complete(run_id=run_id, order_id="ord-chg", product_id="p1", stage="change_analyse", model=tier2, messages=[{"role": "user", "content": "Change order"}])
            for idx, (msg, ord_info) in enumerate(tickets):
                if idx % 4 == 3:  # Ambiguous safety/injury phrasing routed to tier-1 NLU extraction
                    await gw.complete(run_id=run_id, order_id="ord-1", product_id="p1", stage="deliver_nlu", model=tier1, messages=[{"role": "user", "content": f"Extract flags: {msg}"}])
            ms4 = round((time.perf_counter() - t0) * 1000.0, 2)
            s4 = ledger.summarize_run(run_id)
            results["model_assisted_nlu"] = {
                "model_calls": s4["entries"], "tokens": s4["total_tokens"],
                "total_cost_usd": s4["total_cost_usd"],
                "cost_per_delivery_usd": round(s4["by_stage"]["deliver_nlu"]["cost_usd"] / 40.0, 8),
                "latency_ms": ms4,
            }

            return {
                "label": "CONTROLLED_METERED_MOCK_GATEWAY_BENCHMARK",
                "workload_tickets": 40,
                "strategies": results,
            }
    finally:
        srv.shutdown()


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run_benchmark()), indent=2))
