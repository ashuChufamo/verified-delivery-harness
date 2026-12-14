"""Per-run USD budget enforcement and kill switch."""
from __future__ import annotations

from harness.db import HarnessDB


class BudgetExceededError(RuntimeError):
    """Raised when a run exceeds its budget or is manually killed."""


class BudgetGuard:
    """Tracks run-level spend and enforces hard budget + kill switch."""

    def __init__(self, db: HarnessDB, default_budget_usd: float) -> None:
        self.db = db
        self.default_budget_usd = float(default_budget_usd)

    def initialize_run(self, run_id: str, budget_usd: float | None = None) -> dict:
        limit = self.default_budget_usd if budget_usd is None else float(budget_usd)
        return self.db.init_run_budget(run_id, limit)

    def ensure_active(self, run_id: str) -> dict:
        state = self.db.get_run_budget(run_id)
        if state is None:
            state = self.db.init_run_budget(run_id, self.default_budget_usd)
        if state["killed"]:
            raise BudgetExceededError(
                state["kill_reason"] or f"Run {run_id} stopped by kill switch"
            )
        if float(state["spent_usd"]) >= float(state["budget_usd"]) > 0.0:
            self.db.kill_run(
                run_id,
                f"Budget exhausted: ${state['spent_usd']:.4f} >= ${state['budget_usd']:.4f}",
            )
            raise BudgetExceededError(
                f"Budget exhausted for run {run_id}: ${state['spent_usd']:.4f}"
            )
        return state

    def record_spend(self, run_id: str, amount_usd: float) -> dict:
        state = self.db.add_spend_and_check(
            run_id, float(amount_usd), self.default_budget_usd
        )
        if state["killed"]:
            raise BudgetExceededError(state["kill_reason"])
        return state

    def kill(self, run_id: str, reason: str = "Manual kill switch") -> None:
        self.db.kill_run(run_id, reason)
