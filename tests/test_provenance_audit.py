"""Regression tests for mold provenance auditing.

Synthetic molds + transcripts (domain-independent). The auditor must fail a
mold when: a confirmed parameter lacks supporting evidence, a conflicting
rule is marked confirmed, an inferred parameter is presented as confirmed,
or a default lacks an explicit_defaults provenance record.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from audit_mold_provenance import audit_mold


def _transcript(person: str, reply: str) -> list[dict]:
    return [{"person_id": person, "question": "rules?", "answer": {"reply": reply}}]


def _mold(rules=None, learned=None, defaults=None):
    return {
        "product_id": "p",
        "domain": "general_operations",
        "request_text": "",
        "learned_params": learned or {},
        "rules": rules or [],
        "explicit_defaults": defaults or [],
    }


def test_confirmed_param_without_evidence_is_flagged():
    """Recorded confirmed + no transcript/request support -> overclaim."""
    mold = _mold(
        learned={"policy_facts": {"contact_window_days": 7}},
        rules=[{"rule_id": "R1", "description": "refund within 7 days",
                "source_stakeholder": "ops", "status": "confirmed"}],
    )
    rep = audit_mold(mold, _transcript("ops", "We usually reply quickly."))
    assert rep["verdict"] == "fail"
    assert any("R1" in o for o in rep["overclaims"])
    entry = next(e for e in rep["entries"] if e["id"] == "R1")
    assert entry["computed_status"] in {"inferred", "default"}


def test_conflicting_rule_marked_confirmed_is_flagged():
    """Stakeholder says spoiled->credit; mold rule says refund -> conflict."""
    mold = _mold(
        learned={"policy_facts": {"spoiled_photo_outcome": "refund"}},
        rules=[{
            "rule_id": "R2",
            "description": "Refund spoiled items with photo within 7 days",
            "preconditions": ["spoiled == True"], "decision_logic": "refund",
            "source_stakeholder": "accounts", "status": "confirmed",
        }],
    )
    rep = audit_mold(
        mold,
        _transcript("accounts", "Spoiled items get store credit for the meal, "
                                "and only with a photo; without one we move no money."),
    )
    assert rep["verdict"] == "fail"
    spoiled = next(e for e in rep["entries"] if e["id"] == "policy_facts.spoiled_photo_outcome")
    assert spoiled["computed_status"] == "unresolved_conflict"
    assert spoiled["conflicting_evidence"]
    rule = next(e for e in rep["entries"] if e["id"] == "R2")
    assert rule["computed_status"] == "unresolved_conflict"
    assert any("conflict" in o for o in rep["overclaims"])


def test_inferred_param_presented_as_confirmed_is_flagged():
    """Stakeholder mentions photos but not 'damaged' -> inferred, not confirmed."""
    mold = _mold(
        learned={"policy_facts": {"photo_required_issue_types": ["spoiled", "damaged"]}},
        rules=[{
            "rule_id": "R3",
            "description": "Photo needed for damaged goods",
            "preconditions": [], "decision_logic": "ask for photo",
            "source_stakeholder": "accounts", "status": "confirmed",
        }],
    )
    rep = audit_mold(
        mold, _transcript("accounts", "We ask for a photo for spoiled items only.")
    )
    photo = next(e for e in rep["entries"] if e["id"] == "policy_facts.photo_required_issue_types")
    assert photo["computed_status"] == "inferred"
    assert rep["verdict"] == "fail"


def test_default_param_without_provenance_record_is_flagged():
    """A value with zero evidence and no explicit_defaults entry -> overclaim."""
    mold = _mold(learned={"approval_channel": "#accounts"})
    rep = audit_mold(mold, _transcript("ops", "I handle day-to-day tickets."))
    chan = next(e for e in rep["entries"] if e["id"] == "approval_channel")
    assert chan["computed_status"] == "default"
    assert chan["has_explicit_default_record"] is False
    assert any("explicit_defaults" in o for o in rep["overclaims"])


def test_supported_confirmed_param_passes():
    """Literal stakeholder support -> confirmed, no overclaim."""
    mold = _mold(
        learned={"policy_facts": {"missing_item_outcome": "refund"}},
        rules=[{
            "rule_id": "R1",
            "description": "Missing items are refunded to the card at item price",
            "preconditions": ["missing_item"], "decision_logic": "refund missing items",
            "source_stakeholder": "accounts", "status": "confirmed",
        }],
    )
    rep = audit_mold(
        mold, _transcript("accounts", "Missing items are refunded to the card at the meal's price.")
    )
    missing = next(e for e in rep["entries"] if e["id"] == "policy_facts.missing_item_outcome")
    assert missing["computed_status"] == "confirmed"
    assert missing["stakeholder"] == "accounts"
    rule = next(e for e in rep["entries"] if e["id"] == "R1")
    assert rule["computed_status"] == "confirmed"
    # parameter confirmed; rule confirmed -> no overclaims for these entries
    assert not any("missing_item_outcome" in o or o.startswith("R1") for o in rep["overclaims"])


def test_default_with_provenance_record_passes():
    """Default + explicit_defaults entry -> honestly recorded, no overclaim."""
    mold = _mold(
        learned={"approval_channel": "#accounts"},
        defaults=[{"field": "approval_channel", "value": "#accounts",
                   "provenance": "llm_analysis", "status": "default"}],
    )
    rep = audit_mold(mold, _transcript("ops", "I handle tickets."))
    assert rep["verdict"] == "pass"
    chan = next(e for e in rep["entries"] if e["id"] == "approval_channel")
    assert chan["computed_status"] == "default"
    assert chan["has_explicit_default_record"] is True
