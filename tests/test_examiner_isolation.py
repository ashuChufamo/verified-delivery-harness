import os
import stat
import subprocess
import sys
from pathlib import Path
import pytest

from harness.builder import AutonomousBuilder
from harness.examiner import IndependentExaminer
from harness.examiner_isolation import (
    ExaminerVault,
    ExaminerVerdict,
    IsolationViolationError,
)
from harness.mold import Mold, MoldRule


def test_builder_isolation_enforced(tmp_path: Path):
    vault = ExaminerVault(tmp_path / "examiner_vault")
    builder_ok = tmp_path / "workdir" / "products" / "halden"
    builder_ok.mkdir(parents=True)
    vault.assert_builder_isolated(builder_ok)

    with pytest.raises(IsolationViolationError):
        vault.assert_builder_isolated(tmp_path / "examiner_vault" / "halden")

    with pytest.raises(IsolationViolationError):
        vault.assert_builder_isolated(tmp_path)


def test_verdict_sanitization_hides_holdout_details(tmp_path: Path):
    vault = ExaminerVault(tmp_path / "examiner_vault")
    verdict = ExaminerVerdict(
        product_id="halden",
        version="v1",
        passed=False,
        total_checks=5,
        passed_checks=4,
        failed_checks=1,
        money_check_repeats=2,
        mutation_caught_count=1,
        mutation_total_count=1,
        behavioral_failures=["Refund exceeded line remaining paid amount"],
        rule_coverage={"R6": ["holdout_test_r6_secret"]},
    )
    sanitized = vault.sanitize_for_builder(verdict)
    assert set(sanitized.keys()) == {
        "passed",
        "total_checks",
        "failed_checks",
        "behavioral_failures",
    }
    assert "holdout_test_r6_secret" not in str(sanitized)


def test_os_permissions_stripped_env_and_standalone_product_execution(tmp_path: Path):
    """Prove:
    1. Vault & holdouts enforce 0700/0600 permissions.
    2. Generated product executes completely standalone with PYTHONPATH=repo_dir ONLY (no harness/src).
    3. Subprocess launched with stripped env cannot read SIMHOURS_REGISTRATION_SECRET, HARNESS_GITHUB_TOKEN, or EXAMINER_*.
    """
    vault = ExaminerVault(tmp_path / "examiner_vault")
    holdout_path = vault.write_holdout_spec("p1", "v1", {"secret_case": "must_stay_isolated"})

    vault_mode = stat.S_IMODE(os.stat(vault.vault_root).st_mode)
    file_mode = stat.S_IMODE(os.stat(holdout_path).st_mode)
    assert vault_mode == 0o700
    assert file_mode == 0o600

    # Build a standalone product outside harness tree
    prod_dir = tmp_path / "isolated_product"
    mold = Mold(
        product_id="p1",
        client_name="Standalone Test",
        domain="custom_ops",
        version="v1",
        virtual_now="2026-12-14T10:00:00Z",
        request_text="Standalone check",
        business_objectives=["Run standalone"],
        entities_and_relationships=[{"entity": "Req", "relates_to": "Acct"}],
        decision_precedence=["RULE-1"],
        service_interfaces=[{"name": "svc_do"}],
        permissions_and_approvals={"approval_limit_cents": 10000, "approval_channel": "#ops"},
        state_transitions=[{"from": "open", "to": "done", "trigger": "ok"}],
        financial_constraints={"currency": "USD"},
        scheduled_events=[{"kind": "schedule.tick"}],
        failure_handling={"retries": 3},
        acceptance_criteria=["Zero errors"],
        stakeholders=[],
        rules=[
            MoldRule(
                rule_id="RULE-1",
                description="Require approval above $100",
                source_stakeholder="ops",
                source_conversation_ref="conv#Q1",
                preconditions=["eligible == True"],
                decision_logic="Approve > $100",
                exceptions=[],
                required_side_effects=[],
                reason="Policy check",
                status="confirmed",
                applicable_policy_version="v1",
                check_id="CHK-1",
                priority=10,
                when={"eligible": True},
                action={"outcome": "ok", "check_approval_threshold": True, "service_calls": []},
            )
        ],
    )
    AutonomousBuilder().generate(repo_dir=prod_dir, mold=mold, order_id="ord-iso")

    # Verify zero `harness.` imports in any generated file
    for pyf in prod_dir.glob("*.py"):
        txt = pyf.read_text(encoding="utf-8")
        assert "from harness" not in txt and "import harness" not in txt

    # Execute standalone product in isolated subprocess (stripped env, NO harness src in PYTHONPATH!)
    examiner = IndependentExaminer(vault)
    isolated_env = examiner._isolated_env(prod_dir)
    isolated_env["PYTHONPATH"] = str(prod_dir)
    # Simulate sensitive env vars existing on parent process ONLY
    old_sec = os.environ.get("SIMHOURS_REGISTRATION_SECRET")
    old_ex = os.environ.get("EXAMINER_SECRET_TEST")
    os.environ["SIMHOURS_REGISTRATION_SECRET"] = "parent-only-secret"
    os.environ["EXAMINER_SECRET_TEST"] = "parent-only-examiner-secret"
    try:
        probe = (
            "import os, app; "
            "assert 'SIMHOURS_REGISTRATION_SECRET' not in os.environ; "
            "assert 'EXAMINER_SECRET_TEST' not in os.environ; "
            "r1 = app.evaluate_policy_snapshot(eligible=True, amount_cents=10000); "
            "r2 = app.evaluate_policy_snapshot(eligible=True, amount_cents=10001); "
            "assert r1['requires_approval'] is False and r2['requires_approval'] is True; "
            "print('STANDALONE_ISOLATED_OK')"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(prod_dir),
            env=isolated_env,
            capture_output=True,
            text=True,
            check=True,
        )
        assert "STANDALONE_ISOLATED_OK" in proc.stdout
    finally:
        if old_sec is None:
            os.environ.pop("SIMHOURS_REGISTRATION_SECRET", None)
        else:
            os.environ["SIMHOURS_REGISTRATION_SECRET"] = old_sec
        if old_ex is None:
            os.environ.pop("EXAMINER_SECRET_TEST", None)
        else:
            os.environ["EXAMINER_SECRET_TEST"] = old_ex
