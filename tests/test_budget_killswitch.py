from pathlib import Path
import pytest

from harness.budget import BudgetExceededError, BudgetGuard
from harness.db import HarnessDB


def test_budget_exceeded_triggers_kill_switch(tmp_path: Path):
    db = HarnessDB(tmp_path / "b.db")
    guard = BudgetGuard(db, default_budget_usd=1.0)
    guard.initialize_run("run-b", 1.0)

    state = guard.record_spend("run-b", 0.6)
    assert state["killed"] == 0

    with pytest.raises(BudgetExceededError):
        guard.record_spend("run-b", 0.5)

    with pytest.raises(BudgetExceededError):
        guard.ensure_active("run-b")


def test_manual_kill_switch(tmp_path: Path):
    db = HarnessDB(tmp_path / "k.db")
    guard = BudgetGuard(db, default_budget_usd=10.0)
    guard.initialize_run("run-k", 10.0)
    guard.kill("run-k", "Emergency stop")

    with pytest.raises(BudgetExceededError, match="Emergency stop"):
        guard.ensure_active("run-k")
