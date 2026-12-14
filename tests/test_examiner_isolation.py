from pathlib import Path
import pytest

from harness.examiner_isolation import (
    ExaminerVault,
    ExaminerVerdict,
    IsolationViolationError,
)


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
