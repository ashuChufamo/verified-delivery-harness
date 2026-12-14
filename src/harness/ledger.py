"""Automatic ledger recording and aggregation from day one."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from harness.db import HarnessDB, utc_now_iso


class LedgerRecorder:
    """Writes every stage execution to SQLite and append-only JSONL under ledger/."""

    def __init__(self, db: HarnessDB, ledger_dir: Path) -> None:
        self.db = db
        self.ledger_dir = ledger_dir
        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        self._file_lock = threading.Lock()

    def record_stage(
        self,
        *,
        run_id: str,
        order_id: str,
        product_id: str,
        stage: str,
        harness: str,
        model: str,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cached_tokens: int = 0,
        cost_usd: float = 0.0,
        duration_ms: float = 0.0,
        outcome: str = "ok",
        commit_sha: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        row_id = self.db.insert_ledger_entry(
            run_id=run_id,
            order_id=order_id,
            product_id=product_id,
            stage=stage,
            harness=harness,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cached_tokens=cached_tokens,
            cost_usd=cost_usd,
            duration_ms=duration_ms,
            outcome=outcome,
            commit_sha=commit_sha,
            metadata=metadata,
        )
        entry = {
            "id": row_id,
            "timestamp": utc_now_iso(),
            "run_id": run_id,
            "order_id": order_id,
            "product_id": product_id,
            "stage": stage,
            "harness": harness,
            "model": model,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cached_tokens": cached_tokens,
            "cost_usd": round(float(cost_usd), 8),
            "duration_ms": round(float(duration_ms), 3),
            "outcome": outcome,
            "commit_sha": commit_sha,
            "metadata": metadata or {},
        }
        target = self.ledger_dir / f"{product_id}.jsonl"
        with self._file_lock:
            with target.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")
        return entry

    def summarize_run(self, run_id: str) -> dict[str, Any]:
        rows = self.db.list_ledger_entries(run_id=run_id)
        by_stage: dict[str, dict[str, Any]] = {}
        total_cost = 0.0
        total_ms = 0.0
        total_tokens = 0
        for row in rows:
            st = row["stage"]
            bucket = by_stage.setdefault(
                st,
                {"count": 0, "cost_usd": 0.0, "duration_ms": 0.0, "tokens": 0},
            )
            tokens = (
                int(row["prompt_tokens"])
                + int(row["completion_tokens"])
                + int(row["cached_tokens"])
            )
            bucket["count"] += 1
            bucket["cost_usd"] += float(row["cost_usd"])
            bucket["duration_ms"] += float(row["duration_ms"])
            bucket["tokens"] += tokens
            total_cost += float(row["cost_usd"])
            total_ms += float(row["duration_ms"])
            total_tokens += tokens

        return {
            "run_id": run_id,
            "entries": len(rows),
            "total_cost_usd": round(total_cost, 8),
            "total_duration_ms": round(total_ms, 3),
            "total_tokens": total_tokens,
            "by_stage": by_stage,
        }
