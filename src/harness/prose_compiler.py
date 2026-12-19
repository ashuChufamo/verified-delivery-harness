"""Domain-independent unstructured prose-to-MoldRule compiler.

Extracts structured business rules, thresholds, time windows, exceptions,
approval policies, scheduled tasks, and tool bindings from free-form
stakeholder answers and dynamic MCP `tools/list` schemas.
"""
from __future__ import annotations

import re
from typing import Any

from harness.mold import MoldRule


def _to_cents(raw_num: str) -> int:
    return int(round(float(raw_num) * 100))


def _pick_tool(tools: list[dict[str, Any]], keywords: tuple[str, ...]) -> str | None:
    for t in tools:
        name = str(t.get("name", "")).lower()
        if any(k in name for k in keywords):
            return str(t["name"])
    return None


def _pick_lookup_tool(tools: list[dict[str, Any]]) -> str | None:
    for t in tools:
        if t.get("role") == "lookup":
            return str(t["name"])
        name = str(t.get("name", "")).lower()
        if any(k in name for k in ("lookup", "get_", "_get", "fetch", "find_")):
            return str(t["name"])
    return None


def compile_rules_from_prose(
    *,
    request_text: str,
    change_text: str | None,
    qa_entries: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    policy_version: str,
    conv_rel_path: str,
) -> tuple[list[MoldRule], dict[str, Any], list[dict[str, Any]]]:
    """Compile arbitrary prose stakeholder answers + tool schemas into executable MoldRules."""
    combined_entries = list(qa_entries)
    full_text = "\n".join(
        [request_text, change_text or "", *[str(e.get("answer", "")) for e in combined_entries]]
    )
    lower = full_text.lower()

    # Discover approval threshold & channel dynamically from prose
    approval_limit_cents: int | None = None
    for pat in (
        r"approval\s+limit(?:\s+drops|\s+changes|\s+is)?(?:\s+to)?\s*[\$€£](\d+(?:\.\d{1,2})?)",
        r"(?:above|over|exceeding|>)\s*[\$€£](\d+(?:\.\d{1,2})?)[^.\n]{0,50}(?:requires?|needs?|waits?\s+for)\s*[\w'’\- ]{0,30}approval",
        r"[\$€£](\d+(?:\.\d{1,2})?)[^.\n]{0,50}(?:needs?|requires?|waits?\s+for)\s+[\w'’\- ]{0,30}approval",
        r"requires?\s+approval\s+(?:above|over|when\s+above)\s*[\$€£](\d+(?:\.\d{1,2})?)",
    ):
        m = re.search(pat, change_text or full_text, re.IGNORECASE)
        if m:
            approval_limit_cents = _to_cents(m.group(1))
            break

    chan_match = re.search(r"(#[a-z0-9_-]+)", full_text, re.IGNORECASE)
    approval_channel = chan_match.group(1) if chan_match else "#approvals"

    lookup_tool = _pick_lookup_tool(tools)
    approve_tool = _pick_tool(tools, ("dispatch", "approve", "issue", "create", "accept", "fulfill", "authorize", "reschedule", "repair"))
    reject_tool = _pick_tool(tools, ("reject", "decline", "deny", "cancel"))
    escalate_tool = _pick_tool(tools, ("escalate", "handoff", "hand_to", "flag", "note"))
    sched_tool = _pick_tool(tools, ("audit", "sweep", "reminder", "digest", "cron", "batch"))

    # Discover scheduled event name dynamically
    sched_match = re.search(r"\b(schedule\.[a-z0-9_.-]+)\b", full_text, re.IGNORECASE)
    sched_kind = sched_match.group(1) if sched_match else "schedule.*"

    rules: list[MoldRule] = []
    defaults: list[dict[str, Any]] = []

    if approval_limit_cents is None:
        approval_limit_cents = 25000
        defaults.append(
            {
                "field": "approval_limit_cents",
                "value": approval_limit_cents,
                "reason": "DEFAULT: Safe $250.00 approval limit when prose omitted an explicit threshold",
            }
        )

    def _source_for(keyword: str) -> tuple[str, str]:
        for e in combined_entries:
            if keyword in str(e.get("answer", "")).lower():
                return str(e.get("person_id", "stakeholder")), str(e.get("conversation_ref", f"{conv_rel_path}#brief"))
        if combined_entries:
            return str(combined_entries[0].get("person_id", "brief")), str(combined_entries[0].get("conversation_ref", f"{conv_rel_path}#brief"))
        return "brief", f"{conv_rel_path}#brief"

    # Rule extraction from prose sentences across Q&A + change order
    # Priority 10: Escalation / safety / tamper / dispute triggers
    esc_triggers: list[str] = []
    for kw in ("tamper", "safety", "injury", "fraud", "dispute", "legal", "hazard", "unauthorized_mod"):
        if kw in lower:
            esc_triggers.append(kw)
    if esc_triggers or "escalate" in lower or "hand to a person" in lower or "human review" in lower:
        src, ref = _source_for("escalate" if "escalate" in lower else esc_triggers[0] if esc_triggers else "person")
        when_clauses = [{"escalate": True}]
        for kw in esc_triggers:
            when_clauses.append({kw: True})
        rules.append(
            MoldRule(
                rule_id="RULE-ESCALATE",
                description=f"Escalate sensitive/flagged cases ({', '.join(esc_triggers) or 'flagged'}) to a human without financial movement.",
                source_stakeholder=src,
                source_conversation_ref=ref,
                preconditions=["any escalation trigger active"],
                decision_logic="Hand to a person; execute zero payouts or approvals",
                exceptions=[],
                required_side_effects=[escalate_tool] if escalate_tool else [],
                reason="Prose stakeholder escalation/risk control rule",
                status="confirmed",
                applicable_policy_version=policy_version,
                check_id="CHK-RULE-ESCALATE",
                priority=10,
                when={"any": when_clauses},
                action={
                    "outcome": "escalated_to_person",
                    "delivery_status": "handled",
                    "helpdesk_status": "with_person",
                    "service_calls": ([{"tool": escalate_tool}] if escalate_tool else []),
                },
            )
        )

    # Priority 20: Time / age / expiry / conflict rejection rules
    # Extract max allowed days or hours from prose (e.g., "within 90 days", "expires after 180 days", "more than 365 days")
    expiry_days: int | None = None
    for pat in (
        r"(?:outside|after|exceeds?|more\s+than|over)\s+(\d+)\s+days",
        r"within\s+(\d+)\s+days\s+of\s+(?:purchase|delivery|installation|activation|claim)",
        r"(\d+)-day\s+(?:warranty|coverage|claim|eligibility|window)",
    ):
        m = re.search(pat, change_text or full_text, re.IGNORECASE)
        if m:
            expiry_days = int(m.group(1))
            break

    if expiry_days is not None:
        src, ref = _source_for("day")
        rules.append(
            MoldRule(
                rule_id="RULE-OUTSIDE-WINDOW",
                description=f"Reject requests older than {expiry_days} days from reference date (using virtual_now).",
                source_stakeholder=src,
                source_conversation_ref=ref,
                preconditions=[f"days_since > {expiry_days}", "critical_override != True"],
                decision_logic=f"Decline when days_since > {expiry_days}",
                exceptions=["critical_override if explicitly confirmed"],
                required_side_effects=[reject_tool] if reject_tool else [],
                reason=f"Extracted {expiry_days}-day eligibility boundary from stakeholder prose",
                status="confirmed",
                applicable_policy_version=policy_version,
                check_id="CHK-RULE-OUTSIDE-WINDOW",
                priority=20,
                when={"all": [{"days_since__gt": expiry_days}, {"priority_override__ne": True}]},
                action={
                    "outcome": "declined_expired",
                    "delivery_status": "rejected",
                    "service_calls": ([{"tool": reject_tool}] if reject_tool else []),
                },
            )
        )

    # Priority 25: Explicit conflict / ineligible flag
    if "conflict" in lower or "ineligible" in lower or "void" in lower:
        src, ref = _source_for("ineligible" if "ineligible" in lower else "void")
        rules.append(
            MoldRule(
                rule_id="RULE-INELIGIBLE",
                description="Reject requests marked ineligible, voided, or conflicted.",
                source_stakeholder=src,
                source_conversation_ref=ref,
                preconditions=["ineligible == True or voided == True"],
                decision_logic="Reject claim/request with zero side effects",
                exceptions=[],
                required_side_effects=[reject_tool] if reject_tool else [],
                reason="Prose eligibility guard",
                status="confirmed",
                applicable_policy_version=policy_version,
                check_id="CHK-RULE-INELIGIBLE",
                priority=25,
                when={"any": [{"ineligible": True}, {"voided": True}, {"slot_conflict": True}]},
                action={
                    "outcome": "rejected_ineligible",
                    "delivery_status": "rejected",
                    "service_calls": ([{"tool": reject_tool}] if reject_tool else []),
                },
            )
        )

    # Priority 30: High-value / exception approval & standard fulfillment
    # Check if prose mentions deductible/fee
    fee_match = re.search(r"\$(\d+(?:\.\d{1,2})?)\s+(?:deductible|service\s+fee|inspection\s+fee|copay|fee)", full_text, re.IGNORECASE)
    fee_cents = _to_cents(fee_match.group(1)) if fee_match else 0

    src_app, ref_app = _source_for("approval")
    svc_calls = [{"tool": approve_tool}] if approve_tool else []
    rules.append(
        MoldRule(
            rule_id="RULE-APPROVE-AND-FULFILL",
            description=(
                f"Fulfill eligible requests via {approve_tool or 'domain_action'}; "
                f"require approval in {approval_channel} strictly above ${approval_limit_cents / 100:.2f}"
                + (f" (minus ${fee_cents / 100:.2f} fee/deductible)." if fee_cents else ".")
            ),
            source_stakeholder=src_app,
            source_conversation_ref=ref_app,
            preconditions=["eligible == True"],
            decision_logic=f"Compute net cents; if > {approval_limit_cents} request approval in {approval_channel}, else fulfill immediately",
            exceptions=[f"Exactly ${approval_limit_cents / 100:.2f} does not require approval"],
            required_side_effects=[approve_tool] if approve_tool else [],
            reason="Primary fulfillment & dual-control threshold extracted from prose",
            status="confirmed",
            applicable_policy_version=policy_version,
            check_id="CHK-RULE-FULFILL",
            priority=50,
            when={"any": [{"eligible": True}, {"claim_amount_cents__gt": 0}, {"amount_cents__gt": 0}]},
            action={
                "outcome": "fulfilled",
                "delivery_status": "handled",
                "deduct_cents": fee_cents,
                "check_approval_threshold": True,
                "service_calls": svc_calls,
            },
        )
    )

    params = {
        "approval_limit_cents": approval_limit_cents,
        "approval_channel": approval_channel,
        "expiry_days": expiry_days,
        "fee_cents": fee_cents,
        "lookup_tool": lookup_tool,
        "approve_tool": approve_tool,
        "reject_tool": reject_tool,
        "escalate_tool": escalate_tool,
        "scheduled_kind": sched_kind,
        "scheduled_tool": sched_tool,
    }
    return rules, params, defaults
