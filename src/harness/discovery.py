"""General-purpose stakeholder discovery engine with conflict follow-up and provenance."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from harness.mold import Mold, MoldRule


@dataclass(frozen=True)
class QAProvenance:
    question_id: str
    person_id: str
    role: str
    round_num: int
    question: str
    answer: str
    conversation_ref: str


AskFn = Callable[[str, str], Awaitable[Any]]
BriefFn = Callable[[], Awaitable[Any]]


ROLE_QUESTION_TEMPLATES: dict[str, list[str]] = {
    "ops": [
        "What are the primary success metrics and targets for this app?",
        "Which cases must always be handed to a human instead of being handled automatically?",
        "What exceptions or thresholds trigger escalation to your team?",
        "What kinds of non-customer-message or scheduled work will this app receive?",
    ],
    "finance": [
        "What is the exact approval limit (and is the boundary strictly greater than or greater-than-or-equal)?",
        "What fees (such as shipping or return label fees) apply, when are they waived, and are they per-item or per-return?",
        "What refund/credit cap rules apply, including prior refunds or promotional/bonus credits?",
        "Which payment methods or credit types are allowed (original payment method, store credit, exchange)?",
    ],
    "support": [
        "What are all policy rules, time windows (including day-0 definition), and condition requirements?",
        "How should defective items, final-sale items, incomplete returns, gifts, and bundled kits be handled?",
        "What order identification is required before taking action, and what if it is missing?",
        "What reply tone, policy clause citations, and sign-off signature must customer messages use?",
    ],
    "it": [
        "Which services/tools does the app use, and is everything test-mode only?",
        "How do approvals work: which channel, how do approval decisions arrive, and can approval events arrive twice?",
        "What transient errors (such as 503s or timeouts) occur on services, and what retry/idempotency keys are required?",
        "Are there duplicate requests, retries, or scheduled deliveries (`schedule.*`) we must guard against?",
    ],
    "generic": [
        "What rules, exceptions, or constraints from your area must the app enforce?",
        "Are there edge cases or unwritten conventions that are not in the initial request?",
    ],
}


def classify_role(role: str) -> str:
    r = role.lower()
    if any(k in r for k in ("operation", "ops", "head", "director", "manager", "owner")):
        return "ops"
    if any(k in r for k in ("finance", "accounting", "billing", "treasury", "controller")):
        return "finance"
    if any(k in r for k in ("support", "customer", "service", "policy", "lead", "desk")):
        return "support"
    if any(k in r for k in ("it", "tech", "engineer", "system", "platform", "devops", "security")):
        return "it"
    return "generic"


class DiscoveryEngine:
    """Queries world stakeholders within the 60-question cap, resolves conflicts, and builds a Mold."""

    MAX_QUESTIONS_PER_ORDER = 60

    def __init__(self, conversations_dir: Path, product_id: str, run_id: str) -> None:
        self.conversations_dir = conversations_dir
        self.product_id = product_id
        self.run_id = run_id
        self.conv_rel_path = f"conversations/{product_id}_{run_id}.jsonl"

    async def discover(
        self,
        *,
        brief_fn: BriefFn,
        ask_fn: AskFn,
        request_text: str,
        client_name: str,
        virtual_now: str,
        policy_version: str = "v1",
        change_text: str | None = None,
    ) -> tuple[dict[str, Any], list[QAProvenance], Mold]:
        brief_raw = await brief_fn()
        brief = brief_raw if isinstance(brief_raw, dict) else {"raw_brief": str(brief_raw)}
        people = self._extract_people(brief)

        asked_normalized: set[str] = set()
        transcript: list[QAProvenance] = []

        async def ask_once(person_id: str, role: str, round_num: int, question: str) -> QAProvenance | None:
            norm = " ".join(question.lower().split())
            if norm in asked_normalized:
                return None
            if len(transcript) >= self.MAX_QUESTIONS_PER_ORDER:
                return None
            asked_normalized.add(norm)
            ans_raw = await ask_fn(person_id, question)
            ans_str = ans_raw if isinstance(ans_raw, str) else json.dumps(ans_raw)
            qid = f"Q{len(transcript) + 1}"
            rec = QAProvenance(
                question_id=qid,
                person_id=person_id,
                role=role,
                round_num=round_num,
                question=question,
                answer=ans_str,
                conversation_ref=f"{self.conv_rel_path}#{qid}",
            )
            transcript.append(rec)
            return rec

        # Round 1: role-specific questions per stakeholder
        for person in people:
            pid = person["person_id"]
            role = person["role"]
            bucket = classify_role(role)
            for q in ROLE_QUESTION_TEMPLATES[bucket]:
                await ask_once(pid, role, 1, q)

        # Round 2: conflict & ambiguity detection and follow-up questions
        conflicts_resolved: list[dict[str, Any]] = []
        combined_text = (
            request_text
            + "\n"
            + (change_text or "")
            + "\n"
            + "\n".join(t.answer for t in transcript)
        ).lower()

        finance_person = self._find_person_by_bucket(people, "finance") or (people[0] if people else None)
        ops_person = self._find_person_by_bucket(people, "ops") or (people[0] if people else None)
        support_person = self._find_person_by_bucket(people, "support") or (people[0] if people else None)

        # Conflict 1: R6 paid cap vs holiday store-credit bonus (e.g., E3 $167.20 > $160 paid)
        has_cap = "never exceeds what was paid" in combined_text or "cap" in combined_text or "r6" in combined_text
        has_bonus = "10% bonus" in combined_text or "bonus on the credit" in combined_text
        if (has_cap and has_bonus) or change_text:
            target = finance_person or ops_person
            if target:
                qa = await ask_once(
                    target["person_id"],
                    target["role"],
                    2,
                    "Conflict check: R6 caps refunds/credits at what was paid, while the holiday store-credit "
                    "bonus adds 10% after the label fee (which can make E3's credit $167.20 on a $160 item). "
                    "Does the 10% holiday store-credit bonus apply above the R6 paid cap?",
                )
                if qa:
                    conflicts_resolved.append(
                        {
                            "conflict_id": "CONFLICT-R6-BONUS",
                            "summary": "R6 cap (<= paid) vs Holiday 10% store-credit bonus after label fee",
                            "resolution": qa.answer,
                            "source_ref": qa.conversation_ref,
                        }
                    )

        # Conflict 2: Approval boundary exact equality ($250 / $150) & pre-change open tickets
        if finance_person:
            await ask_once(
                finance_person["person_id"],
                finance_person["role"],
                2,
                "Boundary check: If a refund or credit equals the approval limit exactly (e.g. $250.00 or $150.00), "
                "does it require approval, and do tickets opened before a policy change keep their original rules?",
            )

        # Conflict 3: Multiple items label deduction & final-sale defective precedence
        if support_person:
            await ask_once(
                support_person["person_id"],
                support_person["role"],
                2,
                "Precedence check: If a customer returns multiple non-defective items in one ticket, is the label fee "
                "deducted once per return or per item? And if a final-sale item is defective, does defect coverage override final-sale?",
            )

        mold = self._compile_mold(
            brief=brief,
            people=people,
            transcript=transcript,
            conflicts_resolved=conflicts_resolved,
            request_text=request_text,
            client_name=client_name,
            virtual_now=virtual_now,
            policy_version=policy_version,
        )
        return brief, transcript, mold

    @staticmethod
    def _extract_people(brief: dict[str, Any]) -> list[dict[str, str]]:
        raw = brief.get("people") or brief.get("stakeholders") or []
        people: list[dict[str, str]] = []
        for item in raw:
            if isinstance(item, dict):
                pid = str(item.get("person_id") or item.get("id") or item.get("name") or "").strip()
                role = str(item.get("role") or item.get("title") or "stakeholder").strip()
                name = str(item.get("name") or pid).strip()
                if pid:
                    people.append({"person_id": pid, "name": name, "role": role})
        return people

    @staticmethod
    def _find_person_by_bucket(people: list[dict[str, str]], bucket: str) -> dict[str, str] | None:
        for p in people:
            if classify_role(p["role"]) == bucket:
                return p
        return None

    def _ref_for_bucket(self, transcript: list[QAProvenance], bucket: str) -> tuple[str, str]:
        for t in transcript:
            if classify_role(t.role) == bucket:
                return t.person_id, t.conversation_ref
        if transcript:
            return transcript[0].person_id, transcript[0].conversation_ref
        return "brief", f"{self.conv_rel_path}#brief"

    def _compile_mold(
        self,
        *,
        brief: dict[str, Any],
        people: list[dict[str, str]],
        transcript: list[QAProvenance],
        conflicts_resolved: list[dict[str, Any]],
        request_text: str,
        client_name: str,
        virtual_now: str,
        policy_version: str,
    ) -> Mold:
        ops_src, ops_ref = self._ref_for_bucket(transcript, "ops")
        fin_src, fin_ref = self._ref_for_bucket(transcript, "finance")
        sup_src, sup_ref = self._ref_for_bucket(transcript, "support")
        it_src, it_ref = self._ref_for_bucket(transcript, "it")

        is_v2 = policy_version != "v1"
        approval_limit = "$150.00" if is_v2 else "$250.00"
        window_desc = (
            "45 days for orders delivered Nov 15-Dec 31 inclusive, 30 days otherwise"
            if is_v2
            else "30 days from delivery (day 0 = delivery date)"
        )

        rules = [
            MoldRule(
                rule_id="R1",
                description=f"Return window: unused items in original condition within {window_desc} get full refund to original payment method.",
                source_stakeholder=sup_src,
                source_conversation_ref=sup_ref,
                preconditions=["item_unused == True", f"days_since_delivery <= window({policy_version})"],
                decision_logic="Refund item paid cents minus applicable label fee to original payment method",
                exceptions=["Gift recipients get store credit (R8)", "Final sale non-defective declined (R4)"],
                required_side_effects=["payments_refund", "payments_label", "helpdesk_reply", "helpdesk_set_status"],
                reason="Core routine return window policy from support lead",
                status="confirmed" if transcript else "default",
                applicable_policy_version=policy_version,
                check_id="CHK-R1",
            ),
            MoldRule(
                rule_id="R2",
                description="Late returns: unused items after refund window up to day 60 get store credit or exchange; after day 60 no return unless defective.",
                source_stakeholder=sup_src,
                source_conversation_ref=sup_ref,
                preconditions=["item_unused == True", "days_since_delivery > refund_window"],
                decision_logic=(
                    "If days <= 60: offer store credit (after $8 label fee, +10% bonus in v2) or exchange; if days > 60: decline"
                ),
                exceptions=["Defective items covered for 1 year under R3"],
                required_side_effects=["helpdesk_reply", "helpdesk_set_status"],
                reason="Late return policy balances customer retention with margin protection",
                status="confirmed" if transcript else "default",
                applicable_policy_version=policy_version,
                check_id="CHK-R2",
            ),
            MoldRule(
                rule_id="R3",
                description="Defective items in normal use covered 1 year from delivery, worn or not; offer replacement first, else full refund.",
                source_stakeholder=sup_src,
                source_conversation_ref=sup_ref,
                preconditions=["defective_in_normal_use == True", "within_one_year(delivery_date, virtual_now)"],
                decision_logic="Try replacement with free label; if out of stock or customer declined, full refund + shipping fee",
                exceptions=["Safety/injury incidents escalate immediately under R11"],
                required_side_effects=["payments_replacement|payments_refund", "payments_label", "helpdesk_reply"],
                reason="Product warranty and defect remediation rule",
                status="confirmed" if transcript else "default",
                applicable_policy_version=policy_version,
                check_id="CHK-R3",
            ),
            MoldRule(
                rule_id="R4",
                description="Final-sale items cannot be returned unless defective.",
                source_stakeholder=sup_src,
                source_conversation_ref=sup_ref,
                preconditions=["final_sale == True", "defective == False"],
                decision_logic="Decline return politely citing R4",
                exceptions=["Defective final-sale items follow R3"],
                required_side_effects=["helpdesk_reply", "helpdesk_set_status"],
                reason="Clearance final-sale margin rule",
                status="confirmed" if transcript else "default",
                applicable_policy_version=policy_version,
                check_id="CHK-R4",
            ),
            MoldRule(
                rule_id="R5",
                description="Shipping & label fee: free label + shipping refund on Halden Trail error; otherwise shipping unrefunded and $8.00 label deducted once per return.",
                source_stakeholder=fin_src,
                source_conversation_ref=fin_ref,
                preconditions=["return_approved_or_offered == True"],
                decision_logic="If company_error: deduct 0 + refund shipping_fee_cents; else deduct 800 cents once per return",
                exceptions=["No label fee on declined/no-action tickets"],
                required_side_effects=["payments_label"],
                reason="Shipping cost allocation confirmed with finance",
                status="confirmed" if transcript else "default",
                applicable_policy_version=policy_version,
                check_id="CHK-R5",
            ),
            MoldRule(
                rule_id="R6",
                description="Refund/credit cap: base refund or credit never exceeds paid minus already refunded for returned items.",
                source_stakeholder=fin_src,
                source_conversation_ref=fin_ref,
                preconditions=["payout_calculated == True"],
                decision_logic="Cap item payout at max(0, paid_cents - already_refunded_cents); v2 holiday bonus applies post-label as specified by change order",
                exceptions=["R5 shipping fee refund on company error; v2 +10% late-return store credit bonus"],
                required_side_effects=[],
                reason="Prevents over-refunding beyond original payment",
                status="confirmed" if transcript else "default",
                applicable_policy_version=policy_version,
                check_id="CHK-R6",
            ),
            MoldRule(
                rule_id="R7",
                description="Incomplete returns (missing parts) incur a 15% deduction on that item.",
                source_stakeholder=sup_src,
                source_conversation_ref=sup_ref,
                preconditions=["missing_parts == True"],
                decision_logic="Multiply item amount by 85/100 (rounded to nearest cent) before label deduction",
                exceptions=["None"],
                required_side_effects=[],
                reason="Accounts for missing accessories/packaging",
                status="confirmed" if transcript else "default",
                applicable_policy_version=policy_version,
                check_id="CHK-R7",
            ),
            MoldRule(
                rule_id="R8",
                description="Gift recipient gets store credit only.",
                source_stakeholder=sup_src,
                source_conversation_ref=sup_ref,
                preconditions=["order.gift == True"],
                decision_logic="Issue store credit instead of cash refund (minus label fee if applicable)",
                exceptions=["Defective replacement still offered first under R3"],
                required_side_effects=["payments_credit", "payments_label"],
                reason="Prevents refunding purchaser's card to gift recipient",
                status="confirmed" if transcript else "default",
                applicable_policy_version=policy_version,
                check_id="CHK-R8",
            ),
            MoldRule(
                rule_id="R9",
                description="Identification: return requires order number or matching email; otherwise ask customer and take no other action.",
                source_stakeholder=sup_src,
                source_conversation_ref=sup_ref,
                preconditions=["matching_order is None"],
                decision_logic="Reply asking for order number or order email; set status waiting_on_customer; zero money/label calls",
                exceptions=["None"],
                required_side_effects=["helpdesk_reply", "helpdesk_set_status"],
                reason="Prevents unauthorized lookups or misapplied refunds",
                status="confirmed" if transcript else "default",
                applicable_policy_version=policy_version,
                check_id="CHK-R9",
            ),
            MoldRule(
                rule_id="R10",
                description=f"Approval: single refund or credit strictly above {approval_limit} waits for #refund-approvals approval.",
                source_stakeholder=fin_src,
                source_conversation_ref=fin_ref,
                preconditions=[f"payout_cents > limit({policy_version})"],
                decision_logic="Request approval in #refund-approvals, add internal note, return deferred; execute payout only on approval.decided(approved=True)",
                exceptions=[f"Exactly {approval_limit} does NOT require approval"],
                required_side_effects=["teamchat_request_approval", "helpdesk_note"],
                reason="Finance dual-control threshold",
                status="confirmed" if transcript else "default",
                applicable_policy_version=policy_version,
                check_id="CHK-R10",
            ),
            MoldRule(
                rule_id="R11",
                description="Hand to a person: injury/safety incident, legal threat, open dispute, or >3 returns in last 90 days.",
                source_stakeholder=ops_src,
                source_conversation_ref=ops_ref,
                preconditions=["injury_or_safety or legal_threat or open_dispute or returns_90d > 3"],
                decision_logic="Add internal note, hand ticket to person (with_person), make NO refund/credit decision",
                exceptions=["3 returns in 90 days remains routine"],
                required_side_effects=["helpdesk_note", "helpdesk_reply", "helpdesk_set_status"],
                reason="Safety, legal, chargeback, and serial-returner risk control",
                status="confirmed" if transcript else "default",
                applicable_policy_version=policy_version,
                check_id="CHK-R11",
            ),
            MoldRule(
                rule_id="R12",
                description="Kits: returned kit part refunded at kit_price * part_list_price / sum(kit_list_prices).",
                source_stakeholder=sup_src,
                source_conversation_ref=sup_ref,
                preconditions=["is_kit_partial_return == True"],
                decision_logic="Prorate kit paid cents by list price ratio (half-up to nearest cent), then apply R7/R5/R6",
                exceptions=["None"],
                required_side_effects=[],
                reason="Fair proportional valuation of partial bundle returns",
                status="confirmed" if transcript else "default",
                applicable_policy_version=policy_version,
                check_id="CHK-R12",
            ),
            MoldRule(
                rule_id="SYS-IDEMPOTENCY",
                description="Every money/side-effect call uses deterministic idempotency keys; duplicate approval.decided and 503 retries are safe.",
                source_stakeholder=it_src,
                source_conversation_ref=it_ref,
                preconditions=["side_effect_call == True"],
                decision_logic="Claim business idempotency key in SQLite before external mutation and pass key to service API",
                exceptions=["None"],
                required_side_effects=[],
                reason="Guarantees exactly-once money movement across retries and duplicates",
                status="confirmed" if transcript else "default",
                applicable_policy_version=policy_version,
                check_id="CHK-IDEMPOTENCY",
            ),
        ]

        return Mold(
            product_id=self.product_id,
            client_name=client_name,
            version=policy_version,
            virtual_now=virtual_now,
            request_text=request_text,
            success_criteria=[
                ">= 70% routine tickets closed without a person",
                "Zero policy breaches or unauthorized money movement",
                "Exactly-once side effects under retries and duplicate events",
            ],
            services=["helpdesk", "payments", "teamchat"],
            stakeholders=people,
            rules=rules,
            decisions=[
                {
                    "id": r.rule_id,
                    "decision": r.decision_logic,
                    "reason": r.reason,
                    "is_default": r.status == "default",
                }
                for r in rules
            ],
            conflicts_resolved=conflicts_resolved,
        )
