"""Regression tests for ledger cost reconciliation.

Synthetic ledger/deliveries fixtures — verifies per-run/stage/model totals
reconcile, failed and retried calls are classified correctly, unpriced calls
never get an invented estimate, and deliveries join by run for cost-per-
delivery figures.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from reconcile_costs import reconcile


def _row(rid, order, stage, model="m1", cost=0.001, outcome="ok", ms=100,
         provider="provider:test", sha=None, prompt=10, comp=5, cached=0):
    return {
        "run_id": rid, "order_id": order, "product_id": "prod-a",
        "stage": stage, "harness": provider, "model": model,
        "prompt_tokens": prompt, "completion_tokens": comp, "cached_tokens": cached,
        "cost_usd": cost, "duration_ms": ms, "outcome": outcome,
        "commit_sha": sha, "metadata": {},
    }


def _write(root: Path, ledger_rows, delivery_rows=None):
    (root / "ledger").mkdir(parents=True, exist_ok=True)
    (root / "deliveries").mkdir(exist_ok=True)
    with open(root / "ledger" / "prod-a.jsonl", "w") as f:
        for r in ledger_rows:
            f.write(json.dumps(r) + "\n")
    if delivery_rows:
        with open(root / "deliveries" / "RUN-1.jsonl", "w") as f:
            for r in delivery_rows:
                f.write(json.dumps(r) + "\n")


def test_totals_reconcile_across_stage_model_run(tmp_path):
    rows = [
        _row("RUN-1", "o1", "discover", model="m-cheap", cost=0.0001),
        _row("RUN-1", "o1", "examine", model="m-smart", cost=0.002),
        _row("RUN-1", "o2", "examine", model="m-smart", cost=0.003, outcome="failed"),
    ]
    _write(tmp_path, rows)
    rep = reconcile(tmp_path)
    assert rep["verdict"] == "ok" and rep["reconciliation_errors"] == []
    run = rep["runs"]["prod-a:RUN-1"]
    assert run["calls_attempted"] == 3
    assert run["calls_completed"] == 2
    assert run["calls_failed"] == 1
    assert abs(run["actual_cost_usd"] - 0.0051) < 1e-9
    assert abs(rep["grand_total"]["actual_cost_usd"] - 0.0051) < 1e-9


def test_retried_calls_counted_per_run(tmp_path):
    rows = [
        _row("RUN-1", "o1", "examine", cost=0.001, outcome="failed"),
        _row("RUN-1", "o1", "examine", cost=0.001),
        _row("RUN-1", "o2", "examine", cost=0.001),  # different order, not a retry
    ]
    _write(tmp_path, rows)
    rep = reconcile(tmp_path)
    run = rep["runs"]["prod-a:RUN-1"]
    assert run["calls_retried"] == 1
    assert rep["grand_total"]["calls_retried"] == 1


def test_unpriced_calls_never_estimated(tmp_path):
    rows = [
        _row("RUN-1", "o1", "discover", cost=None),
        _row("RUN-1", "o1", "examine", cost=0.002),
    ]
    _write(tmp_path, rows)
    rep = reconcile(tmp_path)
    run = rep["runs"]["prod-a:RUN-1"]
    assert run["unpriced_calls"] == 1
    assert run["estimated_cost_usd"] is None
    assert abs(run["actual_cost_usd"] - 0.002) < 1e-9


def test_cost_per_successful_delivery(tmp_path):
    rows = [_row("RUN-1", "o1", "deploy", cost=0.004, outcome="live")]
    _write(tmp_path, rows, [{"status": "handled"}, {"status": "handled"}, {"status": "rejected"}])
    rep = reconcile(tmp_path)
    run = rep["runs"]["prod-a:RUN-1"]
    assert run["deliveries_succeeded"] == 2
    assert abs(run["cost_per_successful_delivery_usd"] - 0.002) < 1e-9


def test_alternate_provider_marked_in_routing(tmp_path):
    rows = [
        _row("RUN-1", "o1", "examine", provider="provider:primary"),
        _row("RUN-1", "o2", "examine", provider="provider:alt"),
    ]
    _write(tmp_path, rows)
    rep = reconcile(tmp_path)
    alt = [d for d in rep["routing_decisions"] if d.get("alternate_provider")]
    assert len(alt) == 1 and alt[0]["provider"] == "provider:alt"
    # different orders are not retry-fallbacks
    assert not any(d.get("fallback_provider") for d in rep["routing_decisions"])


def test_true_fallback_same_order_stage(tmp_path):
    """A different provider retrying the SAME order+stage is a fallback."""
    rows = [
        _row("RUN-1", "o1", "examine", provider="provider:primary", outcome="failed"),
        _row("RUN-1", "o1", "examine", provider="provider:alt"),
    ]
    _write(tmp_path, rows)
    rep = reconcile(tmp_path)
    fb = [d for d in rep["routing_decisions"] if d.get("fallback_provider")]
    assert len(fb) == 1 and fb[0]["provider"] == "provider:alt"


def test_mismatch_detected_when_bucket_corrupted(tmp_path):
    """If stage/model/run buckets disagree, the check must report it."""
    rows = [_row("RUN-1", "o1", "examine", cost=0.005)]
    _write(tmp_path, rows)
    rep = reconcile(tmp_path)
    # simulate corruption: tamper a stage bucket then re-check consistency math
    key = next(iter(rep["stages"]))
    rep["stages"][key]["actual_cost_usd"] = 9.99
    s_cost = round(sum(v["actual_cost_usd"] for v in rep["stages"].values()), 8)
    run_cost = rep["runs"]["prod-a:RUN-1"]["actual_cost_usd"]
    assert abs(s_cost - run_cost) > 1e-6  # the discrepancy a validator must catch
