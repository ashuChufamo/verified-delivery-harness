"""Tests for general-purpose discovery engine, versioned mold, R1-R12 coverage, and 7-mutant suite."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.discovery import DiscoveryEngine
from harness.examiner import IndependentExaminer
from harness.examiner_isolation import ExaminerVault, IsolationViolationError


@pytest.mark.anyio
async def test_discovery_resolves_r6_bonus_conflict_and_builds_complete_mold(tmp_path: Path):
    conv_dir = tmp_path / "conversations"
    conv_dir.mkdir(parents=True)
    engine = DiscoveryEngine(conv_dir, "halden-trail", "run-disc-1")

    brief_data = {
        "request_text": "Automate return and refund desk.",
        "people": [
            {"person_id": "rosa", "name": "Rosa Mendes", "role": "Head of customer operations"},
            {"person_id": "tomas", "name": "Tomás Reyes", "role": "Finance lead"},
            {"person_id": "ivy", "name": "Ivy Chen", "role": "Support team lead"},
            {"person_id": "sam", "name": "Sam Okoro", "role": "IT"},
        ],
    }

    asked_log: list[tuple[str, str]] = []

    async def mock_brief():
        return brief_data

    async def mock_ask(person_id: str, question: str) -> str:
        asked_log.append((person_id, question))
        if "conflict check" in question.lower():
            return "Yes, the holiday 10% store-credit bonus applies on top of the post-label credit amount even if it exceeds original price paid (E3 = $167.20)."
        if person_id == "tomas":
            return "R5 $8 label fee once per return; R6 cap never exceeds what was paid; R10 approval strictly >$250 (>$150 holiday)."
        if person_id == "ivy":
            return "Rules R1-R4, R7-R9, R12. Sign Halden Trail Support."
        if person_id == "rosa":
            return ">=70% routine closed; R11 injury, legal, dispute, >3 returns in 90d."
        return "Test mode only, #refund-approvals, retry 503s, duplicate approval.decided."

    _, transcript, mold = await engine.discover(
        brief_fn=mock_brief,
        ask_fn=mock_ask,
        request_text="Automate return and refund desk.",
        client_name="Halden Trail",
        virtual_now="2026-12-14T10:00:00Z",
        policy_version="v2",
        change_text="Store credit for late returns gets a 10% bonus on the credit amount, after the label fee.",
    )

    assert 1 <= len(transcript) <= 60
    # Zero redundant questions
    normalized = [" ".join(q.lower().split()) for _, q in asked_log]
    assert len(normalized) == len(set(normalized))

    # Explicit conflict resolution recorded
    assert any(c["conflict_id"] == "CONFLICT-R6-BONUS" for c in mold.conflicts_resolved)

    # Write JSON and Markdown mold and verify every rule carries all required provenance fields
    json_path, md_path = mold.write_to_repo(tmp_path)
    assert json_path.exists() and md_path.exists()
    parsed = json.loads(json_path.read_text(encoding="utf-8"))
    rule_ids = {r["rule_id"] for r in parsed["rules"]}
    for expected_rule in [f"R{i}" for i in range(1, 13)]:
        assert expected_rule in rule_ids

    required_fields = {
        "rule_id",
        "description",
        "source_stakeholder",
        "source_conversation_ref",
        "preconditions",
        "decision_logic",
        "exceptions",
        "required_side_effects",
        "reason",
        "status",
        "applicable_policy_version",
        "check_id",
    }
    for r in parsed["rules"]:
        assert required_fields.issubset(r.keys())
        assert r["status"] in {"confirmed", "default"}


def test_independent_examiner_coverage_isolation_and_all_7_mutations(tmp_path: Path):
    vault = ExaminerVault(tmp_path / "examiner_vault")
    examiner = IndependentExaminer(vault)
    builder_dir = tmp_path / "workdir" / "products" / "halden-trail"
    builder_dir.mkdir(parents=True)

    verdict, mutations = examiner.examine(
        product_id="halden-trail",
        version="v2",
        builder_workdir=builder_dir,
        money_repeats=2,
    )

    assert verdict.passed is True
    assert verdict.failed_checks == 0
    assert verdict.money_check_repeats == 2
    assert verdict.mutation_total_count == 7
    assert verdict.mutation_caught_count == 7
    assert all(m.caught for m in mutations), mutations

    # Complete R1-R12 coverage matrix
    for i in range(1, 13):
        assert f"R{i}" in verdict.rule_coverage

    # Isolation audit blocks leaked examiner env vars
    with pytest.raises(IsolationViolationError):
        examiner.verify_full_isolation(
            builder_dir, builder_env={"EXAMINER_SECRET_KEY": "leaked"}
        )
