#!/usr/bin/env python3
"""Deterministic ledger cost reconciliation.

Computes canonical cost/call figures directly from `ledger/*.jsonl` so that
RESULTS.md, the interview evidence sheet and any report quote the same
numbers — no hand-summarized totals, no invented provider prices.

Per (product, run): attempted/completed/failed/retried calls, stages, models,
providers, input/output/cached tokens, actual recorded cost (estimated cost
is NEVER synthesized — rows without a recorded `cost_usd` stay `null`),
latency, successful deliveries (joined from `deliveries/<run>.jsonl`), cost
per successful delivery, and routing/fallback evidence (provider + model per
stage; provider switches are fallback indicators).

`--check` verifies internal consistency: per-stage totals == per-model
totals == per-run totals == grand total. Exits non-zero on mismatch.

Usage:
    reconcile_costs.py --root . [--write-docs] [--check]
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

COMPLETED = {"ok", "passed", "live"}
FAILED = {"failed", "retry_needed", "error", "pipeline_error"}


def load_ledger(root: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for f in sorted((root / "ledger").glob("*.jsonl")):
        for line in f.read_text().splitlines():
            if line.strip():
                d = json.loads(line)
                d["product_id"] = d.get("product_id") or f.stem
                rows.append(d)
    return rows


def _delivery_counts(root: Path) -> dict[str, dict[str, int]]:
    """run_id -> {total, succeeded} from deliveries/<run>.jsonl."""
    out: dict[str, dict[str, int]] = {}
    for f in (root / "deliveries").glob("*.jsonl"):
        rid = f.stem
        rows = [json.loads(l) for l in f.read_text().splitlines() if l.strip()]
        ok = sum(1 for r in rows if r.get("status") in {"handled", "deferred", "ok"})
        out[rid] = {"total": len(rows), "succeeded": ok}
    return out


def reconcile(root: Path) -> dict[str, Any]:
    rows = load_ledger(root)
    deliveries = _delivery_counts(root)

    def bucket() -> dict[str, Any]:
        return {
            "calls_attempted": 0, "calls_completed": 0, "calls_failed": 0,
            "calls_retried": 0, "prompt_tokens": 0, "completion_tokens": 0,
            "cached_tokens": 0, "actual_cost_usd": 0.0, "unpriced_calls": 0,
            "latency_ms": 0.0,
        }

    def add(b: dict[str, Any], r: dict[str, Any]) -> None:
        b["calls_attempted"] += 1
        oc = r.get("outcome")
        if oc in COMPLETED:
            b["calls_completed"] += 1
        if oc in FAILED or r.get("stage") == "pipeline_error":
            b["calls_failed"] += 1
        b["prompt_tokens"] += int(r.get("prompt_tokens") or 0)
        b["completion_tokens"] += int(r.get("completion_tokens") or 0)
        b["cached_tokens"] += int(r.get("cached_tokens") or 0)
        if r.get("cost_usd") is None:
            b["unpriced_calls"] += 1
        else:
            b["actual_cost_usd"] += float(r.get("cost_usd") or 0.0)
        b["latency_ms"] += float(r.get("duration_ms") or 0.0)

    grand = bucket()
    by_run: dict[tuple, dict[str, Any]] = defaultdict(bucket)
    by_stage: dict[tuple, dict[str, Any]] = defaultdict(bucket)
    by_model: dict[tuple, dict[str, Any]] = defaultdict(bucket)
    run_meta: dict[tuple, dict[str, Any]] = defaultdict(
        lambda: {"commit_shas": set(), "providers": set(), "models": set(), "order_ids": set()}
    )
    routing: list[dict[str, Any]] = []
    provider_by_stage_run: dict[tuple, str] = {}

    for r in sorted(rows, key=lambda x: (x.get("run_id") or "", x.get("id") or 0)):
        rid = r.get("run_id") or "unknown"
        pid = r.get("product_id") or "unknown"
        run_k, stage_k, model_k = (pid, rid), (pid, rid, r.get("stage")), (pid, rid, r.get("model"))
        for b in (grand, by_run[run_k], by_stage[stage_k], by_model[model_k]):
            add(b, r)
        m = run_meta[run_k]
        if r.get("commit_sha"):
            m["commit_shas"].add(r["commit_sha"])
        if r.get("harness"):
            m["providers"].add(r["harness"])
        if r.get("model"):
            m["models"].add(r["model"])
        if r.get("order_id"):
            m["order_ids"].add(r["order_id"])
    # dominant model provider per run (majority among real provider:* calls)
    prov_counts: dict[tuple, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in rows:
        prov = str(r.get("harness") or "")
        if prov.startswith("provider:"):
            prov_counts[(r.get("product_id") or "unknown", r.get("run_id") or "unknown")][prov] += 1
    dominant_provider = {
        k: max(v.items(), key=lambda kv: kv[1])[0] for k, v in prov_counts.items() if v
    }
    seen_stage_provider: dict[tuple, str] = {}
    for r in sorted(rows, key=lambda x: (x.get("run_id") or "", x.get("id") or 0)):
        rid = r.get("run_id") or "unknown"
        pid = r.get("product_id") or "unknown"
        prov = str(r.get("harness") or "")
        is_provider = prov.startswith("provider:")
        dom = dominant_provider.get((pid, rid))
        # true fallback = a different provider retried the same order+stage
        sk = (pid, rid, r.get("order_id"), r.get("stage"))
        prev = seen_stage_provider.get(sk)
        if is_provider and sk not in seen_stage_provider:
            seen_stage_provider[sk] = prov
        routing.append({
            "run_id": rid, "product_id": pid, "order_id": r.get("order_id"),
            "stage": r.get("stage"), "model": r.get("model"), "provider": prov,
            "alternate_provider": bool(is_provider and dom and prov != dom),
            "fallback_provider": bool(is_provider and prev and prov != prev),
            "outcome": r.get("outcome"), "cost_usd": r.get("cost_usd"),
            "duration_ms": r.get("duration_ms"),
        })

    def fin(b: dict[str, Any]) -> dict[str, Any]:
        b = dict(b)
        b["actual_cost_usd"] = round(b["actual_cost_usd"], 8)
        b["estimated_cost_usd"] = None  # never synthesized from invented prices
        b["avg_latency_ms"] = round(b["latency_ms"] / b["calls_attempted"], 1) if b["calls_attempted"] else 0.0
        return b

    # retries: calls beyond the first for the same (order, stage) within a run
    retry_by_run: dict[tuple, int] = defaultdict(int)
    seen_call: dict[tuple, int] = defaultdict(int)
    for r in sorted(rows, key=lambda x: (x.get("run_id") or "", x.get("id") or 0)):
        rk = (r.get("product_id") or "unknown", r.get("run_id") or "unknown")
        ck = (rk, r.get("order_id"), r.get("stage"))
        seen_call[ck] += 1
        if seen_call[ck] > 1:
            retry_by_run[rk] += 1
            grand["calls_retried"] += 1

    runs: dict[str, Any] = {}
    for (pid, rid), b in sorted(by_run.items()):
        m = run_meta[(pid, rid)]
        d = deliveries.get(rid, {"total": 0, "succeeded": 0})
        e = fin(b)
        e["calls_retried"] = retry_by_run[(pid, rid)]
        e.update({
            "run_id": rid, "product_id": pid,
            "commit_shas": sorted(m["commit_shas"]),
            "providers": sorted(m["providers"]),
            "models": sorted(m["models"]),
            "order_ids": sorted(m["order_ids"]),
            "deliveries_total": d["total"],
            "deliveries_succeeded": d["succeeded"],
            "cost_per_successful_delivery_usd": (
                round(e["actual_cost_usd"] / d["succeeded"], 8) if d["succeeded"] else None
            ),
        })
        runs[f"{pid}:{rid}"] = e
    stages = {
        f"{pid}:{rid}:{stage}": fin(b) | {"product_id": pid, "run_id": rid, "stage": stage}
        for (pid, rid, stage), b in sorted(by_stage.items())
    }
    models = {
        f"{pid}:{rid}:{model}": fin(b) | {"product_id": pid, "run_id": rid, "model": model}
        for (pid, rid, model), b in sorted(by_model.items())
    }
    report = {
        "source": "ledger/*.jsonl + deliveries/<run>.jsonl (live only; mock benchmarks excluded)",
        "grand_total": fin(grand),
        "runs": runs, "stages": stages, "models": models,
        "routing_decisions": routing,
    }
    # consistency check: stage sums and model sums must equal run totals
    errors = []
    for key, run in runs.items():
        s_cost = round(sum(v["actual_cost_usd"] for k, v in stages.items() if v["run_id"] == run["run_id"] and v["product_id"] == run["product_id"]), 8)
        s_calls = sum(v["calls_attempted"] for k, v in stages.items() if v["run_id"] == run["run_id"] and v["product_id"] == run["product_id"])
        if abs(s_cost - run["actual_cost_usd"]) > 1e-6 or s_calls != run["calls_attempted"]:
            errors.append(f"{key}: stage totals {s_cost}/{s_calls} != run {run['actual_cost_usd']}/{run['calls_attempted']}")
        m_cost = round(sum(v["actual_cost_usd"] for v in models.values() if v["run_id"] == run["run_id"] and v["product_id"] == run["product_id"]), 8)
        m_calls = sum(v["calls_attempted"] for v in models.values() if v["run_id"] == run["run_id"] and v["product_id"] == run["product_id"])
        if abs(m_cost - run["actual_cost_usd"]) > 1e-6 or m_calls != run["calls_attempted"]:
            errors.append(f"{key}: model totals {m_cost}/{m_calls} != run totals")
    t_cost = round(sum(r["actual_cost_usd"] for r in runs.values()), 8)
    t_calls = sum(r["calls_attempted"] for r in runs.values())
    if abs(t_cost - grand["actual_cost_usd"]) > 1e-6 or t_calls != grand["calls_attempted"]:
        errors.append("run totals do not reconcile to grand total")
    report["reconciliation_errors"] = errors
    report["verdict"] = "ok" if not errors else "mismatch"
    return report


def render_md(report: dict[str, Any]) -> str:
    g = report["grand_total"]
    lines = [
        "# Cost Reconciliation (generated by `scripts/reconcile_costs.py` — do not hand-edit)",
        "",
        f"Source: {report['source']}",
        "",
        f"Grand total: **{g['calls_attempted']} calls** "
        f"({g['calls_completed']} completed / {g['calls_failed']} failed / {g['calls_retried']} retried), "
        f"**${g['actual_cost_usd']:.5f}** actual recorded cost "
        f"(estimated cost is never synthesized; `unpriced_calls`={g['unpriced_calls']}), "
        f"tokens {g['prompt_tokens']}+{g['completion_tokens']} "
        f"(cached {g['cached_tokens']}), latency {g['latency_ms'] / 1000:.1f}s total.",
        "",
        "| Product | Run | Calls (done/fail/retry) | Stage count | Models | Actual cost | Deliveries | $/delivery | Commit(s) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for k, r in report["runs"].items():
        n_stages = sum(1 for v in report["stages"].values() if v["run_id"] == r["run_id"] and v["product_id"] == r["product_id"])
        cpd = f"${r['cost_per_successful_delivery_usd']:.6f}" if r["cost_per_successful_delivery_usd"] is not None else "n/a"
        lines.append(
            f"| {r['product_id']} | `{r['run_id'][:8]}` | "
            f"{r['calls_attempted']} ({r['calls_completed']}/{r['calls_failed']}/{r['calls_retried']}) | "
            f"{n_stages} | {', '.join(sorted(set(m.split('-preview')[0] for m in r['models'])))} | "
            f"${r['actual_cost_usd']:.5f} | {r['deliveries_succeeded']}/{r['deliveries_total']} | {cpd} | "
            f"{', '.join(s[:8] for s in r['commit_shas']) or '—'} |"
        )
    lines += [
        "",
        "## Per-stage (run `01a29080` — submitted run)",
        "",
        "| Stage | Calls | Tokens in/out | Cost | Latency | Outcome split |",
        "|---|---|---|---|---|---|",
    ]
    for v in report["stages"].values():
        if v["run_id"].startswith("01a29080"):
            lines.append(
                f"| {v['stage']} | {v['calls_attempted']} | "
                f"{v['prompt_tokens']}/{v['completion_tokens']} | ${v['actual_cost_usd']:.5f} | "
                f"{v['latency_ms'] / 1000:.1f}s | {v['calls_completed']}ok/{v['calls_failed']}fail |"
            )
    lines += [
        "",
        "Routing evidence: `routing_decisions` in `evidence/cost_reconciliation.json` records the actual provider+model per call; "
        "`fallback_provider=true` marks provider fallbacks. Mock benchmark figures are excluded here — they live in RESULTS.md labeled counterfactual.",
        "",
        f"Reconciliation: **{report['verdict']}** ({len(report['reconciliation_errors'])} errors).",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=Path("."))
    ap.add_argument("--write-docs", action="store_true")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    report = reconcile(args.root)
    if args.write_docs:
        (args.root / "evidence" / "cost_reconciliation.json").write_text(
            json.dumps(report, indent=1) + "\n"
        )
        (args.root / "COST_RECONCILIATION.md").write_text(render_md(report))
        print("wrote evidence/cost_reconciliation.json + COST_RECONCILIATION.md")
    else:
        print(json.dumps({k: report[k] for k in ("grand_total", "reconciliation_errors", "verdict")}, indent=1))
    if args.check and report["reconciliation_errors"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
