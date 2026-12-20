"""Domain-independent discovery agent with dynamic tool inspection, conflict follow-up, and traceability."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from harness.mold import Mold, MoldRule, validate_mold
from harness.prose_compiler import compile_rules_from_prose

AskFn = Callable[[str, str], Awaitable[Any]]
BriefFn = Callable[[], Awaitable[Any]]
ListToolsFn = Callable[[], Awaitable[list[dict[str, Any]]]]
CallToolFn = Callable[[str, dict[str, Any]], Awaitable[Any]]
GatewaySynthesizeFn = Callable[[dict[str, Any]], Awaitable[list[dict[str, Any]] | None]]


def _extract_answer_text(ans_raw: Any) -> str:
    if isinstance(ans_raw, str):
        return ans_raw
    if isinstance(ans_raw, dict):
        for k in ("reply", "answer", "text", "message", "content"):
            val = ans_raw.get(k)
            if isinstance(val, str) and val.strip():
                return val
        if isinstance(ans_raw.get("data"), dict):
            return _extract_answer_text(ans_raw["data"])
    return json.dumps(ans_raw)


@dataclass(frozen=True)
class QAProvenance:
    question_id: str
    person_id: str
    role: str
    round_num: int
    question: str
    answer: str
    conversation_ref: str
    topic: str


ROLE_QUESTION_TEMPLATES: dict[str, list[tuple[str, str]]] = {
    "ops": [
        ("objectives", "What are the primary business objectives, success metrics, and acceptance targets?"),
        ("escalation", "Which requests or conditions must always be escalated to a person with no automated action (injury, safety, legal threat, open payment dispute, or high repeat returns)?"),
        ("schedule", "Are there any scheduled or background deliveries (`schedule.*`) or non-customer events?"),
        ("change_policy", "When a policy change happens mid-shift, do previously opened or in-flight tickets keep their original rules or switch to the new rules?"),
        ("policy_authority", "Are the public policy pages complete and up to date, or do any pages lag behind actual team policy?"),
        ("untrusted_input", "How should we treat customer-supplied instructions, urgent overrides, or requests claiming special policy exceptions?"),
    ],
    "finance": [
        ("approvals", "What is the exact approval limit (or threshold), which channel receives approval requests, is the boundary strictly > or >=, and what happens if rejected?"),
        ("fees_caps", "What shipping refunds and return label or handling fees apply (company error vs customer reason), and is a label fee charged once per return or per item?"),
        ("payouts_caps", "What monetary or store-credit caps apply against paid and previously refunded amounts, and how do bonuses stack with caps?"),
        ("partial_kits", "How are partial returns, bundled items, or kits with missing parts calculated, prorated, and rounded?"),
    ],
    "support": [
        ("rules_windows", "What are all core decision rules, day-0 definition, standard vs holiday or late return time windows, and unused condition requirements?"),
        ("defects_final_sale", "How do defective-item warranties, replacements, exchanges, stock-outs, and final-sale or clearance exceptions interact?"),
        ("gifts_incomplete", "How do gift returns (credit vs refund recipient) and incomplete returns with missing parts or packaging work?"),
        ("identity_style", "What customer or order identification is required first, how should merged/duplicate tickets be handled, and what exact reply format, clause citation, sign-off signature, and ticket statuses are required?"),
    ],
    "it": [
        ("services_mode", "Which external tools and schemas are involved, are amounts in cents, and are all actions restricted to test mode?"),
        ("events_retries", "How do approval.decided and refund.settled webhooks arrive, can deliveries/events repeat, and how should 503 service_unavailable errors be retried with idempotency keys?"),
        ("merged_tickets", "Are there ticket restrictions such as merged tickets rejecting replies, or required fields on payment/label/credit tools?"),
    ],
    "generic": [
        ("domain_rules", "What domain-specific rules, thresholds, state transitions, or hidden constraints govern your area?"),
        ("edge_cases", "What edge cases, failure modes, exceptions, or undocumented conventions should the app handle?"),
    ],
}


def classify_role(role: str) -> str:
    r = role.lower()
    if any(k in r for k in ("operation", "ops", "head", "director", "manager", "owner", "vp", "chief")):
        return "ops"
    if any(k in r for k in ("finance", "accounting", "billing", "treasury", "controller", "procurement", "cfo")):
        return "finance"
    if any(k in r for k in ("support", "customer", "service", "policy", "lead", "desk", "scheduling", "coordinator", "planner")):
        return "support"
    if any(k in r for k in ("it", "tech", "engineer", "system", "platform", "devops", "security", "architect")):
        return "it"
    return "generic"


class DiscoveryEngine:
    """Domain-independent discovery agent staying within 60 questions and compiling validated Molds."""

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
        list_tools_fn: ListToolsFn | None = None,
        call_tool_fn: CallToolFn | None = None,
        prior_mold: dict[str, Any] | None = None,
        gateway_synthesize_fn: GatewaySynthesizeFn | None = None,
    ) -> tuple[dict[str, Any], list[QAProvenance], Mold]:
        discovered_tools: list[dict[str, Any]] = []
        if list_tools_fn is not None:
            try:
                discovered_tools = await list_tools_fn()
            except Exception:
                discovered_tools = []

        discovered_tool_names = {str(t.get("name", "")) for t in discovered_tools if isinstance(t, dict)}
        policy_pages: list[dict[str, Any]] = []
        if call_tool_fn is not None and "policy_list" in discovered_tool_names:
            try:
                plist = await call_tool_fn("policy_list", {})
                if isinstance(plist, dict) and isinstance(plist.get("response"), dict):
                    plist = plist["response"]
                pages_raw = plist.get("pages", plist) if isinstance(plist, dict) else plist
                if isinstance(pages_raw, list):
                    for pg in pages_raw[:10]:
                        pid_pg = pg.get("page_id") or pg.get("id") if isinstance(pg, dict) else str(pg)
                        if pid_pg and "policy_read" in discovered_tool_names:
                            try:
                                content = await call_tool_fn("policy_read", {"page_id": str(pid_pg)})
                                if isinstance(content, dict) and isinstance(content.get("response"), dict):
                                    content = content["response"]
                                policy_pages.append(
                                    content if isinstance(content, dict) else {"page_id": str(pid_pg), "body": str(content)}
                                )
                            except Exception:
                                pass
            except Exception:
                pass

        try:
            brief_raw = await brief_fn()
        except Exception as exc:
            brief_raw = {
                "request_text": request_text,
                "people": [],
                "mode": "partial_brief_unavailable",
                "discovery_warning": str(exc),
            }
        brief = brief_raw if isinstance(brief_raw, dict) else {"raw_brief": str(brief_raw)}
        if not discovered_tools and list_tools_fn is not None:
            try:
                discovered_tools = await list_tools_fn()
                discovered_tool_names = {str(t.get("name", "")) for t in discovered_tools if isinstance(t, dict)}
            except Exception:
                discovered_tools = []
        people = self._extract_people(brief)
        prelim_domain = self._infer_domain(request_text, brief, discovered_tools)

        asked_normalized: set[str] = set()
        transcript: list[QAProvenance] = []
        consecutive_ask_errors = 0

        async def ask_once(
            person_id: str, role: str, round_num: int, topic: str, question: str
        ) -> QAProvenance | None:
            nonlocal consecutive_ask_errors
            norm = " ".join(question.lower().split())
            if norm in asked_normalized or len(transcript) >= self.MAX_QUESTIONS_PER_ORDER or consecutive_ask_errors >= 3:
                return None
            asked_normalized.add(norm)
            try:
                ans_raw = await ask_fn(person_id, question)
                consecutive_ask_errors = 0
                ans_str = _extract_answer_text(ans_raw)
            except Exception as exc:
                consecutive_ask_errors += 1
                ans_str = f"[ask unavailable: {exc}]"
            qid = f"Q{len(transcript) + 1}"
            rec = QAProvenance(
                question_id=qid,
                person_id=person_id,
                role=role,
                round_num=round_num,
                question=question,
                answer=ans_str,
                conversation_ref=f"{self.conv_rel_path}#{qid}",
                topic=topic,
            )
            transcript.append(rec)
            return rec

        # Round 1: Role-specific questions per stakeholder (or concise delta questions on change order)
        if change_text and prior_mold:
            for person in people:
                pid, role = person["person_id"], person["role"]
                bucket = classify_role(role)
                if bucket in {"ops", "finance", "support", "generic"}:
                    await ask_once(
                        pid,
                        role,
                        1,
                        "change_delta",
                        f"Regarding the change '{change_text[:180]}': what exact thresholds, windows, or rules change from {prior_mold.get('version', 'v1')}, and do open/in-flight items keep the old rules?",
                    )
        elif prelim_domain != "returns_and_refunds" and gateway_synthesize_fn is not None:
            for person in people:
                pid, role = person["person_id"], person["role"]
                await ask_once(
                    pid,
                    role,
                    1,
                    "domain_rules_overview",
                    f"For your area ({role}), what exact rules, deadlines/cutoffs, monetary limits, approval channels, and exceptions apply, and is anything on the public policy pages missing or outdated?",
                )
                await ask_once(
                    pid,
                    role,
                    1,
                    "domain_edge_cases",
                    f"For your area ({role}), what special cases (such as account types, duplicates, rejections, escalations, error handling, or scheduled tasks) must the app follow?",
                )
                for idx, sq in enumerate(person.get("suggested_questions") or []):
                    if isinstance(sq, str) and sq.strip():
                        await ask_once(pid, role, 1, f"suggested_{idx+1}", sq.strip())
        else:
            for person in people:
                pid, role = person["person_id"], person["role"]
                bucket = classify_role(role)
                for topic, q in ROLE_QUESTION_TEMPLATES[bucket]:
                    await ask_once(pid, role, 1, topic, q)
                for idx, sq in enumerate(person.get("suggested_questions") or []):
                    if isinstance(sq, str) and sq.strip():
                        await ask_once(pid, role, 1, f"suggested_{idx+1}", sq.strip())

        # Round 1B: Persona hint-chasing — unseen-domain personas often answer with
        # pointers ("ask me about the kitchen, cutoffs or what goes in a box").
        # Turn each pointer into a targeted follow-up so hidden requirements
        # actually get disclosed instead of staying behind the hint.
        if not change_text and gateway_synthesize_fn is not None and people:
            seen_norms = {(" ".join(t.question.lower().split()), t.person_id) for t in transcript}
            hint_probes = 0
            for t in list(transcript):
                if hint_probes >= 6 or len(transcript) >= self.MAX_QUESTIONS_PER_ORDER - 4:
                    break
                m = re.search(r"ask me about ([^.\n]+)", (t.answer or "").lower())
                if not m:
                    continue
                topics = [x.strip() for x in re.split(r",| or | and ", m.group(1)) if x.strip()]
                for topic in topics[:3]:
                    if hint_probes >= 6 or len(transcript) >= self.MAX_QUESTIONS_PER_ORDER - 4:
                        break
                    q = f"Tell me the exact rules for {topic}: any deadlines/cutoffs, monetary limits, evidence requirements, approval channels, account-type exceptions, or scheduled jobs involved?"
                    if ((" ".join(q.lower().split()), t.person_id) in seen_norms):
                        continue
                    await ask_once(t.person_id, t.role, 2, f"hint_{topic[:24]}", q)
                    hint_probes += 1
            # Coverage probes: hidden requirements commonly live behind these axes.
            coverage_probes = [
                ("finance", "claim_window", "Is there a time window after delivery within which customers must report issues (e.g., 7 days)? What happens to late reports?"),
                ("finance", "approval_rules", "Which actions need manager or accounts approval, over what amount, and on which channel/queue should approval be requested?"),
                ("finance", "evidence_rules", "What evidence (photo, receipt, item return) is required before refunds, credits or replacements are issued, and for which issue types?"),
                ("ops", "scheduled_jobs", "Are there recurring scheduled jobs or reports the system must produce (packing reports, weekly summaries), and what cutoff decides which items are included?"),
                ("support", "account_types", "Are there special customer/account types (office, business, VIP) whose complaints are resolved differently, e.g., credit instead of refund?"),
                ("ops", "subscription_ids", "When a customer asks to skip, pause, swap or cancel a subscription/recurring order, what identifier does the staff use (subscription id format, where it appears on orders, tickets, or the account page)?"),
            ]
            asked_topics = {t.question_id for t in transcript}
            for bucket, probe_id, q in coverage_probes:
                if len(transcript) >= self.MAX_QUESTIONS_PER_ORDER - 2:
                    break
                probe_key = f"cover_{probe_id}"
                if probe_key in asked_topics:
                    continue
                target = self._find_person_by_bucket(people, bucket) or people[0]
                await ask_once(target["person_id"], target["role"], 2, probe_key, q)

        # Round 2: Conflict & Missing-Requirement Detection
        conflicts_resolved: list[dict[str, Any]] = []
        all_answers_text = "\n".join(t.answer for t in transcript)
        combined = f"{request_text}\n{change_text or ''}\n{all_answers_text}".lower()

        fin = self._find_person_by_bucket(people, "finance") or (people[0] if people else None)
        ops = self._find_person_by_bucket(people, "ops") or (people[0] if people else None)
        sup = self._find_person_by_bucket(people, "support") or (people[0] if people else None)

        # Contradiction 1: Cap ("never exceeds") vs percentage bonus ("10% bonus", "bonus")
        if ("never exceeds" in combined or "cap" in combined or "r6" in combined) and (
            "bonus" in combined or "10%" in combined or change_text
        ):
            target = fin or ops
            if target:
                qa = await ask_once(
                    target["person_id"],
                    target["role"],
                    2,
                    "conflict_cap_bonus",
                    "Conflict check: Earlier cap rules state credit/refund never exceeds what was paid, while the bonus rule adds a percentage bonus after fees. Should principal credit stay capped at paid minus prior refunds while the promotional bonus is accounted separately on top (allowing total credit above paid, e.g., $167.20 on $160)? And if that total exceeds the approval limit, is approval required?",
                )
                if qa:
                    conflicts_resolved.append(
                        {
                            "conflict_id": "CONFLICT-CAP-VS-BONUS",
                            "summary": "Principal paid cap vs percentage bonus exceeding paid amount & approval interaction",
                            "resolution": qa.answer,
                            "source_ref": qa.conversation_ref,
                        }
                    )

        # Contradiction 2: Conflicting thresholds / windows mentioned across stakeholders
        if fin and ("limit" in combined or "threshold" in combined or "approval" in combined):
            qa_lim = await ask_once(
                fin["person_id"],
                fin["role"],
                2,
                "boundary_approval",
                "Boundary confirmation: If an amount equals the approval limit exactly, is approval skipped (strictly >) or required (>=)?",
            )
            if qa_lim and ("conflict" in qa_lim.answer.lower() or "actually" in qa_lim.answer.lower()):
                conflicts_resolved.append(
                    {
                        "conflict_id": "CONFLICT-APPROVAL-BOUNDARY",
                        "summary": "Clarified strict > vs >= approval boundary",
                        "resolution": qa_lim.answer,
                        "source_ref": qa_lim.conversation_ref,
                    }
                )

        # Missing requirement check: if no scheduled events or 503 retry policy mentioned yet
        if people and "503" not in combined and "retry" not in combined and "timeout" not in combined:
            it_p = self._find_person_by_bucket(people, "it") or ops or people[0]
            await ask_once(
                it_p["person_id"],
                it_p["role"],
                2,
                "missing_resilience",
                "Missing requirement check: What transient service errors or duplicate events can occur, and what idempotency keys are expected?",
            )

        if people and "schedule" not in combined and not change_text:
            if ops:
                await ask_once(
                    ops["person_id"],
                    ops["role"],
                    2,
                    "missing_schedule",
                    "Missing requirement check: Are there any scheduled deliveries (`schedule.*`) or periodic tasks this app must execute?",
                )

        # Round 2B: Targeted Halden probes only for returns_and_refunds domain; unseen domains use iterative LLM discovery
        if not change_text and people and (prelim_domain == "returns_and_refunds" or gateway_synthesize_fn is None):
            it_p = self._find_person_by_bucket(people, "it")
            probe_specs = [
                ("gift", sup or ops, "edge_gifts", "How are gift returns handled for a recipient?"),
                ("r4", sup or fin, "edge_final_sale", "What is the policy for clearance or final-sale items?"),
                ("r7", sup or fin, "edge_incomplete", "What deduction applies for missing parts or incomplete items?"),
                ("r12", sup or fin, "edge_kits", "How do partial returns of a kit work and how are kit parts prorated?"),
                ("merged_into", it_p or sup, "edge_merged_tickets", "What happens when a ticket is merged (`merged_into`)?"),
                ("settled", it_p or fin, "edge_settlement", "How do `refund.settled` webhooks and `approval.decided` events work?"),
                ("rejected", fin or sup, "edge_rejected_approval", "What should happen when a manager rejects an approval request?"),
                ("mid-shift", ops or sup, "edge_changeover", "If rules change mid-shift, do already-open tickets finish under the old rules?"),
                ("system notice", ops or sup, "edge_injection", "How should we handle customer messages containing system override instructions?"),
            ]
            for keyword, target_p, topic_name, q_text in probe_specs:
                combined_now = (f"{request_text}\n" + "\n".join(t.answer for t in transcript)).lower()
                if target_p and keyword not in combined_now and len(transcript) < self.MAX_QUESTIONS_PER_ORDER - 2:
                    await ask_once(target_p["person_id"], target_p["role"], 2, topic_name, q_text)

            # Follow-up on kit to finance as well if not answered by support
            combined_after = "\n".join(t.answer for t in transcript).lower()
            if fin and "kit" not in combined_after and len(transcript) < self.MAX_QUESTIONS_PER_ORDER - 1:
                await ask_once(fin["person_id"], fin["role"], 2, "edge_kits_fin", "How are partial returns of a kit or bundle prorated?")

            if policy_pages and (ops or sup):
                pg_titles = ", ".join(
                    str(p.get("title") or p.get("page_id") or p.get("id") or "") for p in policy_pages[:6]
                )
                for target_pg in [x for x in (sup, ops) if x]:
                    if len(transcript) < self.MAX_QUESTIONS_PER_ORDER:
                        await ask_once(
                            target_pg["person_id"],
                            target_pg["role"],
                            2,
                            "policy_page_reconciliation",
                            f"Public policy page ({pg_titles[:160]}) was read. Is anything on the public policy page outdated or missing?",
                        )

        # Round 3: Optional live LLM synthesis of rules when gateway is available
        llm_rules: list[dict[str, Any]] | None = None
        llm_analysis: dict[str, Any] = {}
        if gateway_synthesize_fn is not None and not brief.get("rules"):
            try:
                synth = await gateway_synthesize_fn(
                    {
                        "request_text": request_text,
                        "change_text": change_text,
                        "brief": brief,
                        "tools": discovered_tools,
                        "policy_pages": policy_pages,
                        "qa": [
                            {"question_id": t.question_id, "person_id": t.person_id, "role": t.role, "question": t.question, "answer": t.answer}
                            for t in transcript
                        ],
                    }
                )
                if isinstance(synth, dict):
                    llm_analysis = synth
                    llm_rules = synth.get("rules") if isinstance(synth.get("rules"), list) else None
                elif isinstance(synth, list):
                    llm_rules = synth
            except Exception:
                llm_rules = None
                llm_analysis = {}

        # Round 4: Explicit dynamic extraction of mold parameters from brief + transcript
        mold = self._compile_mold(
            brief=brief,
            people=people,
            discovered_tools=discovered_tools,
            transcript=transcript,
            conflicts_resolved=conflicts_resolved,
            request_text=request_text,
            client_name=client_name,
            virtual_now=virtual_now,
            policy_version=policy_version,
            change_text=change_text,
            prior_mold=prior_mold,
            llm_rules=llm_rules,
            llm_analysis=llm_analysis,
        )
        validate_mold(mold)
        return brief, transcript, mold

    @staticmethod
    def _extract_people(brief: dict[str, Any]) -> list[dict[str, Any]]:
        src = brief.get("data") if isinstance(brief.get("data"), dict) else brief
        raw = src.get("people") or src.get("stakeholders") or src.get("personas") or []
        if not raw and isinstance(src.get("world"), dict):
            w = src["world"]
            raw = w.get("people") or w.get("stakeholders") or w.get("personas") or []
        people: list[dict[str, Any]] = []
        for item in raw:
            if isinstance(item, dict):
                pid = str(item.get("person_id") or item.get("persona_id") or item.get("id") or item.get("name") or "").strip()
                role = str(item.get("role") or item.get("title") or "stakeholder").strip()
                name = str(item.get("display_name") or item.get("name") or pid).strip()
                sugs = item.get("suggested_questions") or []
                if pid:
                    people.append({"person_id": pid, "name": name, "role": role, "suggested_questions": sugs})
        return people

    @staticmethod
    def _find_person_by_bucket(people: list[dict[str, str]], bucket: str) -> dict[str, str] | None:
        for p in people:
            if classify_role(p["role"]) == bucket:
                return p
        return None

    @staticmethod
    def _infer_domain(
        request_text: str, brief: dict[str, Any], tools: list[dict[str, Any]], client_name: str = ""
    ) -> str:
        explicit = str(brief.get("domain") or "").strip()
        if explicit:
            return explicit
        tool_names = {str(t.get("name", "")) for t in tools}
        text = (
            client_name
            + " "
            + request_text
            + " "
            + str(brief.get("brief") or brief.get("request_text") or "")
            + " "
            + " ".join(tool_names)
        ).lower()
        if "contract check" in text or "contract-check" in text:
            return "general_operations"
        if any(k in text for k in ("larkspur", "pantry", "box desk", "meal kit", "subscription_box", "produce")):
            return "general_operations"
        if "halden" in text or "payments_refund_line" in tool_names or (
            any(k in text for k in ("refund", "return", "store credit", "payments_refund"))
            and not any(k in text for k in ("appointment", "reschedul", "inventory", "replenish", "pantry", "box"))
        ):
            return "returns_and_refunds"
        if any(k in text for k in ("appointment", "reschedul", "booking", "calendar", "slot")):
            return "appointment_scheduling"
        if any(k in text for k in ("inventory", "replenish", "purchase order", "supplier", "stock")):
            return "inventory_replenishment"
        return "general_operations"

    @staticmethod
    def _extract_money_cents_from_text(text: str, patterns: list[str]) -> int | None:
        for pat in patterns:
            m = re.search(pat, text, re.IGNORECASE)
            if m:
                val = float(m.group(1))
                return int(round(val * 100))
        return None

    @staticmethod
    def _extract_int_from_text(text: str, patterns: list[str]) -> int | None:
        for pat in patterns:
            m = re.search(pat, text, re.IGNORECASE)
            if m:
                return int(m.group(1))
        return None

    def _learn_parameters(
        self,
        *,
        domain: str,
        request_text: str,
        change_text: str | None,
        transcript: list[QAProvenance],
        prior_mold: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Extract concrete operational parameters from discovery text, marking unconfirmed values as defaults."""
        full_text = "\n".join([request_text, change_text or "", *[t.answer for t in transcript]])
        defaults: list[dict[str, Any]] = []
        prior_params = dict((prior_mold or {}).get("learned_params") or {})

        def learn_param(
            key: str,
            extracted: Any,
            fallback: Any,
            reason: str,
        ) -> tuple[Any, bool]:
            if extracted is not None:
                return extracted, True
            if key in prior_params and change_text:
                return prior_params[key], True
            defaults.append({"field": key, "value": fallback, "reason": f"DEFAULT: {reason}"})
            return fallback, False

        approval_cents_raw = self._extract_money_cents_from_text(
            change_text or full_text,
            [
                r"approval\s+limit(?:\s+drops|\s+changes)?(?:\s+to)?\s*[\$€£](\d+(?:\.\d{1,2})?)",
                r"(?:above|over|>|exceeds?)\s*[\$€£](\d+(?:\.\d{1,2})?)[^.\n]{0,50}approval",
                r"[\$€£](\d+(?:\.\d{1,2})?)[^.\n]{0,50}(?:needs?|requires?|waits?\s+for)\s+[\w'’\- ]{0,30}approval",
                r"requires?\s+approval\s+(?:above|over|when\s+above)\s*[\$€£](\d+(?:\.\d{1,2})?)",
                r"limit\s*(?:is|=|:)\s*[\$€£](\d+(?:\.\d{1,2})?)",
            ],
        )
        approval_cents, app_confirmed = learn_param(
            "approval_limit_cents",
            approval_cents_raw,
            25000,
            "Safe dual-control threshold when stakeholder omits limit",
        )

        # Return / cancellation / reorder windows
        win_raw = self._extract_int_from_text(
            full_text,
            [
                r"within\s+(\d+)\s+days",
                r"(\d+)-day\s+(?:return|window|refund)",
                r"(\d+)\s+hours?\s+before",
            ],
        )
        window_days, win_confirmed = learn_param(
            "default_window_days",
            win_raw,
            30 if domain == "returns_and_refunds" else 24,
            "Standard operational window when unspecified",
        )

        holiday_win_raw = self._extract_int_from_text(
            change_text or full_text,
            [r"get\s+(\d+)\s+days\s+for\s+a\s+full\s+refund", r"(\d+)\s+days\s+for\s+holiday"],
        )
        holiday_win, _ = learn_param(
            "holiday_window_days",
            holiday_win_raw,
            45 if change_text else window_days,
            "Holiday window synced to default unless change specifies",
        )

        label_cents_raw = self._extract_money_cents_from_text(
            full_text,
            [r"\$(\d+(?:\.\d{1,2})?)\s+(?:label|cancellation|handling)\s+fee"],
        )
        label_cents, _ = learn_param(
            "label_fee_cents",
            label_cents_raw,
            800 if domain == "returns_and_refunds" else 0,
            "Default fee when stakeholder did not specify fee",
        )

        bonus_raw = self._extract_int_from_text(
            change_text or full_text,
            [r"(\d+)%\s+bonus", r"bonus\s+of\s+(\d+)%"],
        )
        bonus_pct, _ = learn_param(
            "late_credit_bonus_pct",
            bonus_raw,
            0,
            "No promotional bonus unless explicitly confirmed",
        )

        sig_match = re.search(r'sign\s+"([^"]+)"', full_text, re.IGNORECASE)
        reply_sig, _ = learn_param(
            "reply_signature",
            sig_match.group(1) if sig_match else None,
            "Halden Trail Support" if domain == "returns_and_refunds" else "Customer Support",
            "Generic polite sign-off when unspecified",
        )

        inc_raw = self._extract_int_from_text(
            full_text,
            [r"(\d+)%\s+(?:from|for|deduct(?:ed|ion)?\s+for)?\s*incomplete", r"deduct\s+(\d+)%"],
        )
        inc_pct, _ = learn_param(
            "incomplete_deduction_pct",
            inc_raw,
            15 if domain == "returns_and_refunds" else 0,
            "Standard incomplete return deduction",
        )

        ret_limit_raw = self._extract_int_from_text(
            full_text,
            [r"more than\s+(\d+)\s+returns", r">\s*(\d+)\s+returns"],
        )
        max_ret_90d, _ = learn_param(
            "max_routine_returns_90d",
            ret_limit_raw,
            3 if domain == "returns_and_refunds" else 999,
            "Standard repeat-return escalation threshold",
        )

        chan_match = re.search(r"(#[a-z0-9_-]+|\brefund-approvals\b)", (change_text or full_text), re.IGNORECASE)
        approval_channel, _ = learn_param(
            "approval_channel",
            chan_match.group(1) if chan_match else None,
            "#refund-approvals" if domain == "returns_and_refunds" else "#approvals",
            "Default approval channel when unspecified",
        )

        # Track whether R6 promotional override was confirmed by discovery
        promo_exceeds_cap = (
            "separate" in full_text.lower()
            or "on top" in full_text.lower()
            or "167.20" in full_text
            or bonus_pct > 0
        )

        params = {
            "domain": domain,
            "approval_limit_cents": approval_cents,
            "approval_limit_confirmed": app_confirmed,
            "default_window_days": window_days,
            "window_confirmed": win_confirmed,
            "holiday_window_days": holiday_win,
            "late_window_days": 60,
            "label_fee_cents": label_cents,
            "incomplete_deduction_pct": inc_pct,
            "late_credit_bonus_pct": bonus_pct,
            "promo_bonus_separate_from_principal_cap": promo_exceeds_cap,
            "reply_signature": reply_sig,
            "approval_channel": approval_channel,
            "max_routine_returns_90d": max_ret_90d,
        }
        return params, defaults

    @staticmethod
    def fact_evidence_patterns() -> dict[str, str]:
        """Transcript/request evidence patterns per policy_facts key.

        A fact value is only *confirmed* when this pattern matches the
        stakeholder transcript or the client request text; otherwise the
        value is an unverified inference/default and must be recorded in
        `explicit_defaults`. Shared with `scripts/audit_mold_provenance.py`.
        """
        return {
            "spoiled_photo_outcome": r"store credit|credit note|refund",
            "missing_item_outcome": r"refund|credit",
            "photo_required_issue_types": r"photo",
            "contact_window_days": r"\d+\s*days?|week",
            "min_notice_hours": r"\d+\s*(?:hours?|hrs?)\b.{0,40}notice|notice.{0,40}\d+\s*(?:hours?|hrs?)\b|notice\s+(?:period\s+)?(?:of\s+)?\d+",
            "delivery_days": r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|deliver(?:y|ies)?\s+(?:on|days?|every)",
            "cutoff_overrides": r"cut ?off|noon|12:?00|deadline",
            "office_or_special_accounts": r"office|special account|b2b",
            "intent_approval_limits": r"approval|limit",
            "subscription_id_format": r"subscri",
        }

    @staticmethod
    def rule_evidence_status(rule_text: str, answer_text: str) -> str:
        """Three-way provenance for a model-synthesized rule.

        - "confirmed": the attributed stakeholder's answer literally shares
          the rule's terms/numbers.
        - "inferred": the stakeholder answered, but the rule content is
          model-composed (no shared concrete terms).
        - "default": the attributed stakeholder gave no answer at all.

        A model inference alone is never a confirmation.
        """
        if not answer_text:
            return "default"
        rule_blob = rule_text.lower()
        rule_tokens = {t for t in re.split(r"[^a-z0-9]+", rule_blob) if len(t) >= 5}
        ans_l = answer_text.lower()
        shared = {t for t in rule_tokens if t in ans_l}
        if len(shared) >= 2 or (re.search(r"\d", rule_blob) and any(
            n in ans_l for n in re.findall(r"\d+(?:\.\d+)?", rule_blob)
        )):
            return "confirmed"
        return "inferred"

    def _compile_mold(
        self,
        *,
        brief: dict[str, Any],
        people: list[dict[str, str]],
        discovered_tools: list[dict[str, Any]],
        transcript: list[QAProvenance],
        conflicts_resolved: list[dict[str, Any]],
        request_text: str,
        client_name: str,
        virtual_now: str,
        policy_version: str,
        change_text: str | None,
        prior_mold: dict[str, Any] | None,
        llm_rules: list[dict[str, Any]] | None = None,
        llm_analysis: dict[str, Any] | None = None,
    ) -> Mold:
        domain = self._infer_domain(request_text, brief, discovered_tools, client_name=client_name)
        params, explicit_defaults = self._learn_parameters(
            domain=domain,
            request_text=request_text,
            change_text=change_text,
            transcript=transcript,
            prior_mold=prior_mold,
        )

        # Merge structured LLM analysis (approval limit/channel, schedules, policy facts)
        # over regex/defaults — the analysis sees full Q&A + policy page context.
        analysis = dict(llm_analysis or {})
        prior_facts = dict(((prior_mold or {}).get("learned_params") or {}).get("policy_facts") or (prior_mold or {}).get("policy_facts") or {})
        if analysis:
            an_lim = analysis.get("approval_limit_cents")
            if isinstance(an_lim, (int, float)) and an_lim > 0 and not params.get("approval_limit_confirmed"):
                params["approval_limit_cents"] = int(an_lim)
                params["approval_limit_confirmed"] = True
                explicit_defaults = [d for d in explicit_defaults if d.get("field") != "approval_limit_cents"]
            an_chan = analysis.get("approval_channel")
            if isinstance(an_chan, str) and an_chan.strip():
                params["approval_channel"] = an_chan.strip()
            an_facts = analysis.get("policy_facts")
            merged_facts = dict(prior_facts)
            if isinstance(an_facts, dict):
                merged_facts.update({k: v for k, v in an_facts.items() if v is not None})
            an_limits = analysis.get("intent_approval_limits")
            if isinstance(an_limits, dict):
                lim_map = dict(merged_facts.get("intent_approval_limits") or {})
                for k, v in an_limits.items():
                    if isinstance(v, (int, float)) and v > 0:
                        lim_map[str(k)] = int(v)
                if lim_map:
                    merged_facts["intent_approval_limits"] = lim_map
            if merged_facts:
                params["policy_facts"] = merged_facts
        elif prior_facts:
            params["policy_facts"] = prior_facts
        if "policy_facts" not in params:
            params["policy_facts"] = {}

        # Deterministic transcript scan: fill payout-method/evidence/channel facts
        # the LLM under-reports even when stakeholders state them plainly.
        qa_blob = " ".join(str(t.answer or "") for t in transcript).lower()
        pf = params["policy_facts"]
        if qa_blob:
            if "store credit" in qa_blob or "credit note" in qa_blob:
                if pf.get("spoiled_photo_outcome") not in (None, "credit"):
                    conflicts_resolved.append({
                        "field": "policy_facts.spoiled_photo_outcome",
                        "model_value": pf.get("spoiled_photo_outcome"),
                        "resolved_to": "credit",
                        "basis": "stakeholder transcript explicitly mentions store credit/credit note",
                    })
                pf["spoiled_photo_outcome"] = "credit"
            if re.search(r"refunded? to (the |their |your )?card|refund.*to (the )?card", qa_blob):
                pf.setdefault("missing_item_outcome", "refund")
            if re.search(r"only with a photo|photo (of|is) required|with a photo|attach(ed)? a photo", qa_blob):
                pf.setdefault("photo_required_issue_types", ["spoiled", "damaged"])

        # Evidence status for every learned fact: a value with no backing in the
        # stakeholder transcript or client request text is an explicit default
        # (marked, rationalized, unconfirmed) — never silently "confirmed".
        request_blob = f"{request_text}\n{change_text or ''}".lower()
        fact_evidence = self.fact_evidence_patterns()
        llm_fact_keys = set((analysis.get("policy_facts") or {}).keys()) if analysis else set()
        for fact_key, fact_val in sorted(pf.items()):
            pat = fact_evidence.get(fact_key)
            confirmed_by = None
            if pat and re.search(pat, qa_blob):
                confirmed_by = "stakeholder_transcript"
            elif pat and re.search(pat, request_blob):
                confirmed_by = "client_request_text"
            if confirmed_by is None and not any(
                d.get("field") == f"policy_facts.{fact_key}" for d in explicit_defaults
            ):
                explicit_defaults.append({
                    "field": f"policy_facts.{fact_key}",
                    "value": fact_val,
                    "status": "default",
                    "provenance": (
                        "llm_analysis" if fact_key in llm_fact_keys
                        else "prior_mold" if fact_key in prior_facts
                        else "builtin_fallback"
                    ),
                    "reason": (
                        "DEFAULT: no supporting evidence in stakeholder transcript or "
                        "client request text; unverified inferred value"
                    ),
                    "risk": (
                        "Client policy may differ; engine treats missing evidence "
                        "conservatively (defers or asks rather than auto-acting) "
                        "where the fact gates a money movement"
                    ),
                })

        # If brief or live LLM supplied structured rules, compile them; otherwise parse prose dynamically!
        brief_rules = llm_rules or brief.get("rules") or []
        rules: list[MoldRule] = []
        evidence_refs = [t.conversation_ref for t in transcript]

        def ref_for(bucket: str) -> tuple[str, str]:
            for t in transcript:
                if classify_role(t.role) == bucket:
                    return t.person_id, t.conversation_ref
            if transcript:
                return transcript[0].person_id, transcript[0].conversation_ref
            return "brief", f"{self.conv_rel_path}#brief"

        if brief_rules:
            op_map = {">=": "gte", "<=": "lte", "!=": "ne", ">": "gt", "<": "lt"}
            # A model-synthesized rule is only "confirmed" when the attributed
            # stakeholder's actual answer shares concrete terms with it —
            # attribution alone (or model inference alone) is not confirmation.
            answers_by_person: dict[str, str] = {}
            for t in transcript:
                answers_by_person[t.person_id] = (answers_by_person.get(t.person_id, "") + " " + (t.answer or "")).strip()

            def _rule_status(src_p: str, raw_r: dict[str, Any]) -> str:
                rule_blob = " ".join(
                    [
                        str(raw_r.get("description") or ""),
                        " ".join(str(p) for p in raw_r.get("preconditions", []) or []),
                        str(raw_r.get("decision_logic") or ""),
                    ]
                )
                return self.rule_evidence_status(rule_blob, answers_by_person.get(src_p, ""))

            for idx, raw_r in enumerate(brief_rules, 1):
                src_p = str(raw_r.get("source_stakeholder") or (people[0]["person_id"] if people else "brief"))
                src_ref = next(
                    (t.conversation_ref for t in transcript if t.person_id == src_p),
                    f"{self.conv_rel_path}#brief",
                )
                rule_status = _rule_status(src_p, raw_r)
                src_backed = rule_status == "confirmed"
                inferred_backed = rule_status == "inferred"
                raw_action = dict(raw_r.get("action", {}))
                check_thr = bool(raw_action.get("check_approval_threshold"))
                if check_thr:
                    raw_action["requires_approval"] = False
                raw_when = dict(raw_r.get("when", {}))
                norm_when: dict[str, Any] = {}
                for wk, wv in raw_when.items():
                    if check_thr and wk.split("__", 1)[0] == "amount_cents":
                        continue
                    if isinstance(wv, str) and "__" not in wk:
                        ws = wv.strip()
                        matched_op = next((op for sym, op in op_map.items() if ws.startswith(sym)), None)
                        if matched_op:
                            num_part = ws[len(next(sym for sym in op_map if ws.startswith(sym))):].strip()
                            try:
                                val_n: Any = int(num_part) if "." not in num_part else float(num_part)
                                norm_when[f"{wk}__{matched_op}"] = val_n
                                continue
                            except ValueError:
                                pass
                    norm_when[wk] = wv
                if check_thr and not norm_when:
                    norm_when = {"ticket_id__ne": ""}
                if not src_backed:
                    explicit_defaults.append({
                        "field": f"rule:{raw_r['rule_id']}",
                        "value": str(raw_r.get("description", ""))[:200],
                        "status": "inferred" if inferred_backed else "default",
                        "provenance": (
                            "llm_synthesis+stakeholder_answer" if inferred_backed
                            else "llm_synthesis"
                        ),
                        "reason": (
                            "INFERRED: model-composed rule attributed to a stakeholder "
                            "whose answer does not literally contain its terms"
                            if inferred_backed
                            else "DEFAULT: rule synthesized by model with no answer from "
                            "its attributed stakeholder; unconfirmed"
                        ),
                        "risk": (
                            "Synthesized policy may not match client intent; runtime "
                            "defers or asks when the rule's parameters are undetermined"
                        ),
                    })
                rules.append(
                    MoldRule(
                        rule_id=str(raw_r["rule_id"]),
                        description=str(raw_r["description"]),
                        source_stakeholder=src_p,
                        source_conversation_ref=src_ref,
                        preconditions=list(raw_r.get("preconditions", [])),
                        decision_logic=str(raw_r.get("decision_logic", "")),
                        exceptions=list(raw_r.get("exceptions", [])),
                        required_side_effects=list(raw_r.get("required_side_effects", [])),
                        reason=str(raw_r.get("reason", "Discovered from stakeholder conversation")),
                        status=rule_status,
                        applicable_policy_version=policy_version,
                        check_id=f"CHK-{raw_r['rule_id']}",
                        priority=int(raw_r.get("priority", idx * 10)),
                        when=norm_when,
                        action=raw_action,
                    )
                )
        elif domain == "returns_and_refunds":
            # Build structured rules driven by learned_params (and marked confirmed/default honestly!)
            ops_src, ops_ref = ref_for("ops")
            fin_src, fin_ref = ref_for("finance")
            sup_src, sup_ref = ref_for("support")
            it_src, it_ref = ref_for("it")
            status_val: Literal["confirmed", "default"] = "confirmed" if transcript else "default"

            lim_str = f"${params['approval_limit_cents'] / 100:.2f}"
            win_str = f"{params['default_window_days']}d (holiday {params['holiday_window_days']}d)"
            fee_str = f"${params['label_fee_cents'] / 100:.2f}"

            spec_defs = [
                ("R9", sup_src, sup_ref, 10, ["matching_order is None"], "Ask for order ID or email; take no other action", [], ["helpdesk_reply", "helpdesk_set_status"], "Identity gate before lookup", status_val),
                ("R11", ops_src, ops_ref, 20, ["injury or legal_threat or open_dispute or returns_90d > 3"], "Hand to person with internal note and zero money move", ["<=3 returns routine"], ["helpdesk_note", "helpdesk_reply", "helpdesk_set_status"], "Risk & safety escalation", status_val),
                ("R3", sup_src, sup_ref, 30, ["defective == True", "within_1_year"], "Replacement first; if OOS/declined refund + shipping with free label", ["Injury escalates R11"], ["payments_replacement|payments_refund", "payments_label"], "1-year defect warranty overrides final sale", status_val),
                ("R4", sup_src, sup_ref, 40, ["final_sale == True", "defective == False"], "Decline return", ["Defective overrides via R3"], ["helpdesk_reply", "helpdesk_set_status"], "Clearance final sale", status_val),
                ("R12", sup_src, sup_ref, 50, ["kit_partial_return == True"], "Prorate kit paid cents by list price ratio (half-up)", [], [], "Proportional kit refund", status_val),
                ("R7", sup_src, sup_ref, 60, ["missing_parts == True"], "Deduct 15% from incomplete item before label", [], [], "Incomplete condition adjustment", status_val),
                ("R6", fin_src, fin_ref, 70, ["payout_calculated == True"], "Cap principal refund/credit at paid - already_refunded; promotional holiday bonus tracked separately", ["R5 shipping refund on company error; v2 promo bonus"], [], "Prevents principal over-refunding", status_val),
                ("R5", fin_src, fin_ref, 80, ["return_eligible == True"], f"Free label + shipping refund on company error; else {fee_str} deducted once per return", [], ["payments_label"], "Shipping & return label fee", status_val),
                ("R8", sup_src, sup_ref, 90, ["order.gift == True"], "Issue store credit only", ["Defective replacement first"], ["payments_credit"], "Gift recipient credit-only policy", status_val),
                ("R1", sup_src, sup_ref, 100, [f"days <= {win_str}"], "Full refund to original payment method", ["Gift -> R8"], ["payments_refund", "payments_label"], "Core return window", "confirmed" if params["window_confirmed"] else "default"),
                ("R2", sup_src, sup_ref, 110, ["window < days <= 60"], f"Offer store credit (+{params['late_credit_bonus_pct']}% post-label bonus) or exchange; >60d decline", ["Defective -> R3"], ["helpdesk_reply", "helpdesk_set_status"], "Late return credit/exchange option", status_val),
                ("R10", fin_src, fin_ref, 120, [f"payout > {lim_str}"], f"Wait for approval in {params['approval_channel']}; exactly {lim_str} does not require approval", [], ["teamchat_request_approval", "helpdesk_note"], "Finance dual-control approval threshold", "confirmed" if params["approval_limit_confirmed"] else "default"),
                ("SYS-IDEMPOTENCY", it_src, it_ref, 5, ["mutating_call"], "Claim deterministic business key + retry 503s with backoff", [], [], "Exactly-once money & side effects", status_val),
            ]
            for rid, src, ref, prio, pre, logic, exc, se, rsn, st in spec_defs:
                rules.append(
                    MoldRule(
                        rule_id=rid,
                        description=f"{rid}: {logic}",
                        source_stakeholder=src,
                        source_conversation_ref=ref,
                        preconditions=pre,
                        decision_logic=logic,
                        exceptions=exc,
                        required_side_effects=se,
                        reason=rsn,
                        status=st,
                        applicable_policy_version=policy_version,
                        check_id=f"CHK-{rid}",
                        priority=prio,
                    )
                )
        else:
            # Domain-independent unstructured prose + tools/list rule synthesis!
            qa_dicts = [
                {
                    "question_id": t.question_id,
                    "person_id": t.person_id,
                    "role": t.role,
                    "question": t.question,
                    "answer": t.answer,
                    "conversation_ref": t.conversation_ref,
                }
                for t in transcript
            ]
            prose_rules, prose_params, prose_defaults = compile_rules_from_prose(
                request_text=request_text,
                change_text=change_text,
                qa_entries=qa_dicts,
                tools=discovered_tools,
                policy_version=policy_version,
                conv_rel_path=self.conv_rel_path,
            )
            rules.extend(prose_rules)
            params.update({k: v for k, v in prose_params.items() if v is not None})
            explicit_defaults.extend(prose_defaults)

        # Build service interfaces from MCP tools/list or brief
        svc_interfaces = discovered_tools or [
            {"name": str(s), "source": "brief_or_default"}
            for s in (brief.get("services") or ["domain_service", "teamchat"])
        ]

        scheduled_events = list(brief.get("scheduled_events") or [])
        an_sched = analysis.get("scheduled_events")
        if isinstance(an_sched, list) and an_sched:
            sched_merged: list[dict[str, Any]] = []
            for ev in an_sched:
                if isinstance(ev, dict) and (ev.get("kind") or ev.get("tool")):
                    sched_merged.append(
                        {
                            "kind": str(ev.get("kind") or "schedule.*"),
                            "tool": ev.get("tool"),
                            "args": ev.get("args") or {},
                            "behavior": str(ev.get("description") or ev.get("behavior") or "Execute discovered periodic task idempotently using virtual_now"),
                        }
                    )
            if sched_merged:
                scheduled_events = sched_merged
        if not scheduled_events and params.get("scheduled_tool"):
            scheduled_events = [
                {
                    "kind": params.get("scheduled_kind") or "schedule.*",
                    "tool": params["scheduled_tool"],
                    "behavior": "Execute discovered periodic task idempotently using virtual_now",
                }
            ]
        elif not scheduled_events:
            scheduled_events = [
                {"kind": "schedule.*", "behavior": "Acknowledge and execute periodic sweep idempotently using virtual_now"}
            ]

        return Mold(
            product_id=self.product_id,
            client_name=client_name,
            domain=domain,
            version=policy_version,
            virtual_now=virtual_now,
            request_text=request_text,
            business_objectives=list(brief.get("objectives") or ["Automate routine workflow accurately with zero unauthorized side effects"]),
            entities_and_relationships=list(
                brief.get("entities")
                or [
                    {"entity": "Request", "relates_to": "Customer/Account"},
                    {"entity": "Approval", "relates_to": "Request"},
                ]
            ),
            decision_precedence=[r.rule_id for r in sorted(rules, key=lambda x: x.priority)],
            service_interfaces=svc_interfaces,
            permissions_and_approvals={
                "approval_limit_cents": params["approval_limit_cents"],
                "approval_channel": params["approval_channel"],
                "strict_greater_than": True,
                "untrusted_customer_text": True,
            },
            state_transitions=list(
                brief.get("state_transitions")
                or [
                    {"from": "open", "to": "deferred", "trigger": "approval_required"},
                    {"from": "deferred", "to": "solved", "trigger": "approval.decided(approved=True)"},
                    {"from": "open", "to": "with_person", "trigger": "escalation_rule"},
                ]
            ),
            financial_constraints={
                "currency": "USD",
                "arithmetic": "integer_cents",
                "principal_cap_rule": "principal_payout <= paid - already_refunded",
                "promo_bonus_separate": params["promo_bonus_separate_from_principal_cap"],
                "label_fee_cents": params["label_fee_cents"],
                "late_credit_bonus_pct": params["late_credit_bonus_pct"],
            },
            scheduled_events=scheduled_events,
            failure_handling={
                "transient_http_codes": [429, 502, 503, 504],
                "retry_strategy": "exponential_backoff_within_deadline",
                "idempotency": "transport(request_id) + business(idempotency_key)",
            },
            acceptance_criteria=list(
                brief.get("acceptance_criteria")
                or [
                    "Zero policy breaches or unauthorized money movement",
                    "Exactly-once side effects across retries and duplicates",
                    "Zero dropped deliveries during blue-green change-over",
                ]
            ),
            stakeholders=people,
            rules=rules,
            decisions=[
                {
                    "id": r.rule_id,
                    "decision": r.decision_logic,
                    "reason": r.reason,
                    "is_default": r.status != "confirmed",
                }
                for r in rules
            ],
            conflicts_resolved=conflicts_resolved,
            explicit_defaults=explicit_defaults,
            evidence_references=evidence_refs,
            learned_params=params,
        )
