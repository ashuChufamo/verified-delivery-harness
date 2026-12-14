"""Architectural isolation between builder agents and examiner holdout checks."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class IsolationViolationError(PermissionError):
    """Raised if a builder path or context attempts to overlap the examiner vault."""


@dataclass(frozen=True)
class ExaminerVerdict:
    """Opaque verdict returned to builders/gate: never includes raw holdout test source."""

    product_id: str
    version: str
    passed: bool
    total_checks: int
    passed_checks: int
    failed_checks: int
    money_check_repeats: int
    mutation_caught_count: int
    mutation_total_count: int
    behavioral_failures: list[str] = field(default_factory=list)
    rule_coverage: dict[str, list[str]] = field(default_factory=dict)


class ExaminerVault:
    """Stores holdout checks strictly outside any builder workspace."""

    def __init__(self, vault_root: Path) -> None:
        self.vault_root = vault_root.resolve()
        self.vault_root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.vault_root, 0o700)
        except OSError:
            pass

    def assert_builder_isolated(self, builder_workdir: Path) -> None:
        builder_resolved = builder_workdir.resolve()
        if (
            builder_resolved == self.vault_root
            or self.vault_root in builder_resolved.parents
            or builder_resolved in self.vault_root.parents
        ):
            raise IsolationViolationError(
                f"Builder workdir {builder_resolved} overlaps examiner vault {self.vault_root}"
            )

    def product_checks_dir(self, product_id: str) -> Path:
        safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in product_id)
        d = (self.vault_root / safe_id).resolve()
        if self.vault_root not in d.parents:
            raise IsolationViolationError("Invalid product_id path traversal attempt")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def write_holdout_spec(
        self, product_id: str, version: str, checks_payload: dict[str, Any]
    ) -> Path:
        d = self.product_checks_dir(product_id)
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
        target = d / f"holdout_{version}.json"
        target.write_text(json.dumps(checks_payload, indent=2), encoding="utf-8")
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        return target

    def write_verdict_record(self, verdict: ExaminerVerdict) -> Path:
        d = self.product_checks_dir(verdict.product_id)
        target = d / f"verdict_{verdict.version}.json"
        target.write_text(
            json.dumps(
                {
                    "product_id": verdict.product_id,
                    "version": verdict.version,
                    "passed": verdict.passed,
                    "total_checks": verdict.total_checks,
                    "passed_checks": verdict.passed_checks,
                    "failed_checks": verdict.failed_checks,
                    "money_check_repeats": verdict.money_check_repeats,
                    "mutation_caught_count": verdict.mutation_caught_count,
                    "mutation_total_count": verdict.mutation_total_count,
                    "behavioral_failures": verdict.behavioral_failures,
                    "rule_coverage": verdict.rule_coverage,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return target

    @staticmethod
    def sanitize_for_builder(verdict: ExaminerVerdict) -> dict[str, Any]:
        """Return only pass/fail counts and high-level behavioral summaries to builders."""
        return {
            "passed": verdict.passed,
            "total_checks": verdict.total_checks,
            "failed_checks": verdict.failed_checks,
            "behavioral_failures": list(verdict.behavioral_failures),
        }
