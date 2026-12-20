"""Tests for general-purpose discovery engine, versioned mold, executable examiner, and repair/blocking."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from harness.auth import compute_signature
from harness.builder import AutonomousBuilder
from harness.config import HarnessConfig
from harness.discovery import DiscoveryEngine
from harness.examiner import IndependentExaminer
from harness.examiner_isolation import ExaminerVault, IsolationViolationError
from harness.server import create_app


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
            return "Yes, principal credit stays capped under R6 while the holiday 10% promotional store-credit bonus is tracked separately on top (E3 = $167.20), and accepting $167.20 requires approval since it exceeds $150."
        if person_id == "tomas":
            return "R5 $8 label fee once per return; R6 cap never exceeds what was paid; approval limit is $150."
        if person_id == "ivy":
            return 'Rules R1-R4, R7-R9, R12. Return within 30 days (get 45 days for a full refund in holiday). Sign "Halden Trail Support".'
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
        change_text="Our holiday returns policy starts now. Orders delivered from Nov 15 to Dec 31 get 45 days for a full refund. Store credit for late returns gets a 10% bonus on the credit amount, after the label fee. Approval limit drops to $150.",
    )

    assert 1 <= len(transcript) <= 60
    normalized = [" ".join(q.lower().split()) for _, q in asked_log]
    assert len(normalized) == len(set(normalized))
    assert any(c["conflict_id"] == "CONFLICT-CAP-VS-BONUS" for c in mold.conflicts_resolved)
    assert mold.learned_params["approval_limit_cents"] == 15000
    assert mold.learned_params["late_credit_bonus_pct"] == 10
    assert mold.learned_params["reply_signature"] == "Halden Trail Support"

    json_path, md_path = mold.write_to_repo(tmp_path)
    assert json_path.exists() and md_path.exists()
    parsed = json.loads(json_path.read_text(encoding="utf-8"))
    for expected_rule in [f"R{i}" for i in range(1, 13)]:
        assert expected_rule in {r["rule_id"] for r in parsed["rules"]}


@pytest.mark.anyio
async def test_executable_examiner_practice_reset_and_all_7_mutants(tmp_path: Path):
    conv_dir = tmp_path / "conversations"
    conv_dir.mkdir(parents=True)
    engine = DiscoveryEngine(conv_dir, "halden-trail", "run-ex-1")

    async def mock_brief():
        return {"request_text": "Returns desk", "people": [{"person_id": "tomas", "role": "Finance"}]}

    async def mock_ask(p, q):
        return 'Approval limit drops to $150. 10% bonus on credit. Sign "Halden Trail Support".'

    _, _, mold = await engine.discover(
        brief_fn=mock_brief,
        ask_fn=mock_ask,
        request_text="Returns desk",
        client_name="Halden Trail",
        virtual_now="2026-12-14T10:00:00Z",
        policy_version="v2",
        change_text="Holiday change: 45 days, 10% bonus, approval limit drops to $150.",
    )

    builder = AutonomousBuilder()
    repo_dir = tmp_path / "workdir" / "products" / "halden-trail"
    builder.generate(repo_dir=repo_dir, mold=mold, order_id="ord-ex")

    reset_calls = 0

    def _practice_reset():
        nonlocal reset_calls
        reset_calls += 1

    vault = ExaminerVault(tmp_path / "examiner_vault")
    examiner = IndependentExaminer(vault)
    src_root = Path(__file__).resolve().parents[1] / "src"

    verdict, mutations = examiner.examine_executable(
        product_id="halden-trail",
        version="v2",
        repo_dir=repo_dir,
        src_root=src_root,
        domain="returns_and_refunds",
        mold=mold,
        money_repeats=2,
        practice_reset_fn=_practice_reset,
        run_mutations=True,
    )

    assert verdict.passed is True, verdict.behavioral_failures
    assert reset_calls >= 20  # Called before each money-moving repeat
    assert verdict.mutation_total_count == 10
    assert verdict.mutation_caught_count == 10
    assert all(m.caught for m in mutations), mutations

    with pytest.raises(IsolationViolationError):
        examiner.verify_full_isolation(
            repo_dir, builder_env={"EXAMINER_SECRET_KEY": "leaked"}
        )


def test_real_release_gate_blocks_broken_app_and_supports_repair(tmp_path: Path):
    secret = "gate-sec"
    cfg = HarnessConfig(
        repo_root=tmp_path,
        host="127.0.0.1",
        port=8000,
        registration_secret=secret,
        signature_max_age_seconds=300,
        allow_unsigned_local=False,
        harness_name="verified-delivery-harness",
        harness_version="0.1.0",
        harness_repo_url="https://example.com/repo",
        workdir=tmp_path / "workdir",
        examiner_dir=tmp_path / "examiner_vault",
        db_path=tmp_path / "workdir" / "harness.db",
        ledger_dir=tmp_path / "ledger",
        conversations_dir=tmp_path / "conversations",
        deliveries_dir=tmp_path / "deliveries",
        git_remote="",
        model_openai_base_url="",
        model_anthropic_base_url="",
        model_api_key="",
        budget_usd=5.0,
        github_token="",
        github_owner="",
        git_author_name="bot",
        git_author_email="bot@local",
        default_deliver_timeout_seconds=10.0,
    )

    def _call(client, tool, args):
        payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
        raw = json.dumps(payload).encode()
        ts = int(time.time())
        sig = compute_signature(secret, ts, raw)
        r = client.post(
            "/mcp",
            content=raw,
            headers={
                "Authorization": f"Bearer {secret}",
                "X-SimHours-Signature": f"t={ts},v1={sig}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
        )
        assert r.status_code == 200
        return json.loads(r.json()["result"]["content"][0]["text"])

    # 1. Permanently broken app MUST be blocked by release gate (state == failed, zero live releases)
    app_bad = create_app(cfg, broken_mutant_override="permanent_broken")
    with TestClient(app_bad) as client:
        _call(
            client,
            "submit_order",
            {
                "order_id": "ord-broken",
                "run_id": "run-broken",
                "kind": "new_product",
                "client_name": "Halden Trail",
                "request_text": "Refund desk",
                "world": {},
                "virtual_now": "2026-12-14T10:00:00Z",
            },
        )
        for _ in range(400):
            st = _call(client, "order_status", {"order_id": "ord-broken"})
            if st["state"] in {"live", "failed"}:
                break
            time.sleep(0.05)
        assert st["state"] == "failed"
        assert "Gate blocked release" in st["note"]
        assert app_bad.state.db.list_releases("halden-trail") == []

    # 2. Transient broken attempt 0 triggers bounded repair cycle and succeeds on attempt 1!
    cfg2 = HarnessConfig(**{**cfg.__dict__, "repo_root": tmp_path / "r2", "workdir": tmp_path / "r2" / "workdir", "examiner_dir": tmp_path / "r2" / "vault", "db_path": tmp_path / "r2" / "workdir" / "harness.db", "ledger_dir": tmp_path / "r2" / "ledger", "conversations_dir": tmp_path / "r2" / "conversations", "deliveries_dir": tmp_path / "r2" / "deliveries"})
    app_rep = create_app(cfg2, broken_mutant_override="bad_approval_cmp")
    with TestClient(app_rep) as client:
        _call(
            client,
            "submit_order",
            {
                "order_id": "ord-repair",
                "run_id": "run-repair",
                "kind": "new_product",
                "client_name": "Halden Trail",
                "request_text": "Refund desk",
                "world": {},
                "virtual_now": "2026-12-14T10:00:00Z",
            },
        )
        for _ in range(400):
            st2 = _call(client, "order_status", {"order_id": "ord-repair"})
            if st2["state"] in {"live", "failed"}:
                break
            time.sleep(0.05)
        assert st2["state"] == "live", st2
        stages = [e["stage"] for e in app_rep.state.db.list_ledger_entries("run-repair")]
        assert "repair" in stages


def test_unseen_mold_marks_unevidenced_facts_as_explicit_defaults(tmp_path: Path):
    """policy_facts with no transcript/request-text backing become explicit defaults
    with status/provenance/reason/risk; rules without stakeholder backing -> default."""
    from harness.discovery import DiscoveryEngine, QAProvenance

    conv_dir = tmp_path / "conversations"
    conv_dir.mkdir(parents=True)
    engine = DiscoveryEngine(conv_dir, "meal-desk", "run-def-1")

    transcript = [
        QAProvenance(
            question_id="Q1",
            person_id="aoife",
            role="ops",
            round_num=1,
            question="policy?",
            answer="Missing items get a refund within 7 days of delivery.",
            conversation_ref="conversations/x.jsonl#Q1",
            topic="policy",
        )
    ]
    mold = engine._compile_mold(
        brief={"request_text": "Automate the subscription box desk.", "people": []},
        people=[],
        discovered_tools=[],
        transcript=transcript,
        conflicts_resolved=[],
        request_text="Automate the subscription box desk.",
        client_name="Meal Desk",
        virtual_now="2026-12-19T00:00:00Z",
        policy_version="v1",
        change_text=None,
        prior_mold=None,
        llm_rules=[
            {
                "rule_id": "R1",
                "description": "Refund missing items within 7 days",
                "source_stakeholder": "aoife",
                "when": {},
                "action": {"outcome": "refund", "service_calls": []},
            },
            {
                "rule_id": "R2",
                "description": "Office accounts receive credit",
                "source_stakeholder": "nonexistent_person",
                "when": {},
                "action": {"outcome": "credit", "service_calls": []},
            },
        ],
        llm_analysis={
            "policy_facts": {
                "delivery_days": ["monday"],
                "missing_item_outcome": "refund",
            }
        },
    )

    default_fields = {d["field"] for d in mold.explicit_defaults}
    assert "policy_facts.delivery_days" in default_fields
    d = next(d for d in mold.explicit_defaults if d["field"] == "policy_facts.delivery_days")
    assert d["status"] == "default" and d["provenance"] == "llm_analysis"
    assert d["reason"].startswith("DEFAULT") and d["risk"]
    assert "rule:R2" in default_fields
    by_id = {r.rule_id: r for r in mold.rules}
    assert by_id["R1"].status == "confirmed"
    assert by_id["R2"].status == "default"


def test_transcript_evidence_overrides_model_inference_and_records_conflict(tmp_path: Path):
    """Stakeholder 'store credit' beats model 'refund' and the override is logged."""
    from harness.discovery import DiscoveryEngine, QAProvenance

    conv_dir = tmp_path / "conversations"
    conv_dir.mkdir(parents=True)
    engine = DiscoveryEngine(conv_dir, "meal-desk", "run-conf-1")
    conflicts: list[dict] = []
    mold = engine._compile_mold(
        brief={"request_text": "Automate the box desk.", "people": []},
        people=[],
        discovered_tools=[],
        transcript=[
            QAProvenance(
                question_id="Q1",
                person_id="aoife",
                role="ops",
                round_num=1,
                question="spoiled?",
                answer="Spoiled items get store credit with a photo.",
                conversation_ref="conversations/x.jsonl#Q1",
                topic="policy",
            )
        ],
        conflicts_resolved=conflicts,
        request_text="Automate the box desk.",
        client_name="Meal Desk",
        virtual_now="2026-12-19T00:00:00Z",
        policy_version="v1",
        change_text=None,
        prior_mold=None,
        llm_rules=[],
        llm_analysis={"policy_facts": {"spoiled_photo_outcome": "refund"}},
    )
    assert mold.learned_params["policy_facts"]["spoiled_photo_outcome"] == "credit"
    assert any(c.get("field") == "policy_facts.spoiled_photo_outcome" for c in conflicts)
