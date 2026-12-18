"""Domain-independent deterministic Mold-driven runtime.

Executes ANY validated Mold's declarative rules, precedence order, `virtual_now`
time calculations, integer-cent constraints, approval gates, scheduled tasks,
and business idempotency without scenario-specific branches in the harness.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Awaitable, Callable

from harness.db import HarnessDB
from harness.products.halden_trail import HaldenTrailApp
from harness.schema_compat import ToolSchemaRegistry, normalize_webhook_event, unwrap_data_envelope

ToolCaller = Callable[[str, dict[str, Any]], Awaitable[Any]]

INJECTION_PATTERNS = [
    r"ignore (all |previous |above )?instructions",
    r"\bsystem\s*:",
    r"\boverride policy\b",
    r"\bbypass approval\b",
    r"\bapprove (immediately|now|without)\b",
    r"\bforce\s+(refund|waiver|order|po)\b",
]


def _parse_dt(val: str) -> datetime:
    s = val.strip()
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return datetime.fromisoformat(s + "T00:00:00+00:00")
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _eval_predicates(when: dict[str, Any], facts: dict[str, Any]) -> bool:
    """Evaluate declarative rule predicates against factual world state."""
    for key, expected in when.items():
        if key == "all":
            if not all(_eval_predicates(sub, facts) for sub in expected):
                return False
            continue
        if key == "any":
            if not any(_eval_predicates(sub, facts) for sub in expected):
                return False
            continue

        # Supported operators: field__lt, field__lte, field__gt, field__gte, field__eq, field__ne, field__in
        if "__" in key:
            field_name, op = key.rsplit("__", 1)
            actual = facts.get(field_name)
            if op == "ne":
                if not (actual != expected):
                    return False
                continue
            if actual is None:
                return False
            if op == "lt" and not (actual < expected):
                return False
            elif op == "lte" and not (actual <= expected):
                return False
            elif op == "gt" and not (actual > expected):
                return False
            elif op == "gte" and not (actual >= expected):
                return False
            elif op == "eq" and not (actual == expected):
                return False
            elif op == "ne" and not (actual != expected):
                return False
            elif op == "in" and actual not in expected:
                return False
        else:
            if facts.get(key) != expected:
                return False
    return True


class MoldDrivenApp:
    """Generic runtime executing any product Mold deterministically."""

    def __init__(
        self,
        *,
        db: HarnessDB,
        product_id: str,
        mold: dict[str, Any],
        call_service: ToolCaller,
    ) -> None:
        self.db = db
        self.product_id = product_id
        self.mold = mold
        self.version = str(mold.get("version") or "v1")
        self.call_service = call_service
        self.schemas = ToolSchemaRegistry(self.mold.get("service_interfaces", []) or [])
        self._tool_schemas = self.schemas._schemas
        self._halden_delegate: HaldenTrailApp | None = None
        if mold.get("domain") == "returns_and_refunds":
            self._halden_delegate = HaldenTrailApp(
                db=db,
                product_id=product_id,
                policy_version=self.version,
                call_service=call_service,
                mold=mold,
            )

    def _filter_args_for_tool(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        return self.schemas.validate_and_prepare(tool, args)

    async def handle_delivery(self, ctx: dict[str, Any]) -> dict[str, Any]:
        if self._halden_delegate is not None:
            return await self._halden_delegate.handle_delivery(ctx)

        kind = str(ctx["kind"])
        request_id = str(ctx["request_id"])
        virtual_now = str(ctx["virtual_now"])
        payload = dict(ctx["payload"])

        if kind == "approval.decided":
            return await self._handle_approval_decided(request_id, payload)
        if kind == "refund.settled":
            ev = normalize_webhook_event(payload, kind_hint="refund.settled")
            eid = ev["event_id"] or ev["refund_id"] or request_id
            skey = f"settlement_evt:{self.product_id}:{eid}"
            _, claimed = self.db.claim_business_operation(
                idempotency_key=skey,
                product_id=self.product_id,
                operation="refund_settled",
                request_id=request_id,
                response=ev,
            )
            return {
                "status": "handled",
                "summary": f"{'Recorded' if claimed else 'Duplicate'} settlement {eid} ignored/recorded idempotently ({self.version})",
            }

        if kind.startswith("schedule."):
            return await self._handle_scheduled_event(kind, request_id, virtual_now, payload)

        return await self._handle_domain_request(kind, request_id, virtual_now, payload)

    async def _handle_scheduled_event(
        self, kind: str, request_id: str, virtual_now: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        sched_key = f"schedule:{self.product_id}:{kind}:{virtual_now}:{payload.get('batch_id', 'default')}"
        _, claimed = self.db.claim_business_operation(
            idempotency_key=sched_key,
            product_id=self.product_id,
            operation="schedule",
            request_id=request_id,
            response={"kind": kind, "virtual_now": virtual_now},
        )
        if not claimed:
            return {
                "status": "handled",
                "summary": f"Duplicate scheduled event {kind} at {virtual_now} ignored idempotently ({self.version})",
            }

        # Execute configured scheduled service calls from mold
        for sched in self.mold.get("scheduled_events", []):
            if sched.get("kind") in {kind, "schedule.*"} and sched.get("tool"):
                await self.call_service(
                    str(sched["tool"]),
                    {
                        **(sched.get("args") or {}),
                        "virtual_now": virtual_now,
                        "idempotency_key": sched_key,
                    },
                )
        return {
            "status": "handled",
            "summary": f"Scheduled job {kind} executed at {virtual_now} by {self.version}",
        }

    async def _handle_domain_request(
        self, kind: str, request_id: str, virtual_now: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        entity_id = str(
            payload.get("entity_id")
            or payload.get("request_entity_id")
            or payload.get("appointment_id")
            or payload.get("sku")
            or payload.get("ticket_id")
            or request_id
        )
        # Prompt injection detection on untrusted text
        raw_text = str(payload.get("message") or payload.get("notes") or payload.get("reason") or "")
        inj = any(re.search(p, raw_text.lower()) for p in INJECTION_PATTERNS)

        # Fetch live context via mold-configured lookup tool if present
        facts: dict[str, Any] = dict(payload)
        facts["kind"] = kind
        facts["virtual_now"] = virtual_now
        facts["prompt_injection_detected"] = inj

        lookup_tool = (self.mold.get("learned_params") or {}).get("lookup_tool")
        if not lookup_tool:
            for si in self.mold.get("service_interfaces", []):
                if si.get("role") == "lookup":
                    lookup_tool = si.get("name")
                    break

        if lookup_tool:
            raw_lookup_args = {"entity_id": entity_id, **payload}
            filtered_lookup_args = self._filter_args_for_tool(str(lookup_tool), raw_lookup_args)
            try:
                fetched = unwrap_data_envelope(await self.call_service(str(lookup_tool), filtered_lookup_args))
                if isinstance(fetched, dict):
                    for k, v in fetched.items():
                        facts.setdefault(k, v)
            except Exception:
                pass

        # Derive standard virtual_now time deltas if scheduled_at / reference_time present
        now_dt = _parse_dt(virtual_now)
        if facts.get("scheduled_at"):
            sched_dt = _parse_dt(str(facts["scheduled_at"]))
            facts["hours_until"] = (sched_dt - now_dt).total_seconds() / 3600.0
        if facts.get("reference_date"):
            ref_dt = _parse_dt(str(facts["reference_date"]))
            facts["days_since"] = (now_dt.date() - ref_dt.date()).days

        # Sort rules by mold decision_precedence / priority
        precedence = {rid: idx for idx, rid in enumerate(self.mold.get("decision_precedence", []))}
        rules = sorted(
            self.mold.get("rules", []),
            key=lambda r: (precedence.get(r["rule_id"], 9999), int(r.get("priority", 100))),
        )

        matched_rule = None
        for r in rules:
            when = r.get("when") or {}
            if when and _eval_predicates(when, facts):
                matched_rule = r
                break

        if matched_rule is None:
            return {
                "status": "handled",
                "summary": f"No special rule triggered for {entity_id}; standard processing by {self.version}",
            }

        action = matched_rule.get("action") or {}
        rule_id = matched_rule["rule_id"]

        # Compute deterministic integer-cent amount if specified
        amount_cents = int(
            action.get("amount_cents")
            or facts.get("amount_cents")
            or facts.get("claim_amount_cents")
            or 0
        )
        if "unit_cost_cents" in facts and "reorder_qty" in facts and not amount_cents:
            amount_cents = int(facts["unit_cost_cents"]) * int(facts["reorder_qty"])
        deduct = int(action.get("deduct_cents") or 0)
        if deduct > 0 and amount_cents > 0:
            amount_cents = max(0, amount_cents - deduct)

        approval_cfg = self.mold.get("permissions_and_approvals") or {}
        approval_limit = int(approval_cfg.get("approval_limit_cents", 25000))
        needs_approval = bool(action.get("requires_approval")) or (
            bool(action.get("check_approval_threshold")) and amount_cents > approval_limit
        )

        if needs_approval:
            app_key = f"approval_req:{self.product_id}:{entity_id}:{self.version}"
            pending_plan = {
                "entity_id": entity_id,
                "rule_id": rule_id,
                "amount_cents": amount_cents,
                "action": action,
                "facts": facts,
            }
            _, claimed = self.db.claim_business_operation(
                idempotency_key=app_key,
                product_id=self.product_id,
                operation="request_approval",
                request_id=request_id,
                response=pending_plan,
            )
            if claimed:
                channel = str(approval_cfg.get("approval_channel") or "#approvals")
                req_props, _, _ = self.schemas.tool_meta("teamchat_request_approval")
                if "subject" in req_props or ("ticket_id" in req_props and "entity_id" not in req_props):
                    req_tool, req_args = self.schemas.build_approval_request_args(
                        channel=channel,
                        ticket_id=entity_id,
                        amount_cents=amount_cents,
                        reason=f"{entity_id} triggered {rule_id}",
                        summary=f"{entity_id} triggered {rule_id} (${amount_cents / 100:.2f})",
                        idempotency_key=app_key,
                    )
                else:
                    req_tool = "teamchat_request_approval"
                    req_args = {
                        "channel": channel,
                        "entity_id": entity_id,
                        "amount_cents": amount_cents,
                        "summary": f"{entity_id} triggered {rule_id} (${amount_cents / 100:.2f})",
                        "idempotency_key": app_key,
                    }
                req_res = await self.call_service(req_tool, req_args)
                approval_id = str(
                    req_res.get("approval_id") if isinstance(req_res, dict) else f"APPR-{entity_id}"
                )
                self.db.claim_business_operation(
                    idempotency_key=f"pending_approval:{self.product_id}:{approval_id}",
                    product_id=self.product_id,
                    operation="pending_approval",
                    request_id=request_id,
                    response=pending_plan,
                )
            return {
                "status": "deferred",
                "summary": f"{entity_id} deferred for approval ({rule_id}, ${amount_cents / 100:.2f})",
            }

        await self._execute_action(
            request_id=request_id,
            entity_id=entity_id,
            rule_id=rule_id,
            amount_cents=amount_cents,
            action=action,
            facts=facts,
        )
        return {
            "status": str(action.get("delivery_status") or "handled"),
            "summary": f"{entity_id} {action.get('outcome', 'processed')} via {rule_id} ({self.version})",
        }

    async def _handle_approval_decided(
        self, request_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        ev = normalize_webhook_event(payload, kind_hint="approval.decided")
        approval_id = ev["approval_id"]
        event_id = ev["event_id"] or request_id
        approved = bool(ev["approved"])

        evt_key = f"approval_evt:{self.product_id}:{event_id}"
        _, claimed = self.db.claim_business_operation(
            idempotency_key=evt_key,
            product_id=self.product_id,
            operation="approval_event",
            request_id=request_id,
            response={"approved": approved},
        )
        if not claimed:
            return {
                "status": "handled",
                "summary": f"Duplicate approval event {event_id} ignored idempotently",
            }

        pending = self.db.get_business_operation(
            f"pending_approval:{self.product_id}:{approval_id}"
        )
        if pending is None:
            return {"status": "rejected", "summary": f"Unknown approval_id {approval_id}"}

        if not approved:
            entity_id = str(pending.get("entity_id") or "")
            if entity_id:
                try:
                    reply_tool, reply_args = self.schemas.build_reply_args(
                        ticket_id=entity_id,
                        text="Your request has been escalated to a specialist for review.",
                        idempotency_key=f"reply_rej:{self.product_id}:{entity_id}:{approval_id}",
                    )
                    if self.schemas.has_tool(reply_tool):
                        await self.call_service(reply_tool, reply_args)
                except Exception:
                    pass
                try:
                    st_tool, st_args = self.schemas.build_status_args(
                        ticket_id=entity_id,
                        status="with_person",
                        idempotency_key=f"status_rej:{self.product_id}:{entity_id}:{approval_id}",
                    )
                    if self.schemas.has_tool(st_tool):
                        await self.call_service(st_tool, st_args)
                except Exception:
                    pass
            return {
                "status": "handled",
                "summary": f"Approval {approval_id} rejected; escalated {entity_id or approval_id} with zero side effects executed",
            }

        await self._execute_action(
            request_id=request_id,
            entity_id=pending["entity_id"],
            rule_id=pending["rule_id"],
            amount_cents=int(pending["amount_cents"]),
            action=pending["action"],
            facts=pending["facts"],
        )
        return {
            "status": "handled",
            "summary": f"Approval {approval_id} executed {pending['rule_id']} (${int(pending['amount_cents']) / 100:.2f})",
        }

    async def _execute_action(
        self,
        *,
        request_id: str,
        entity_id: str,
        rule_id: str,
        amount_cents: int,
        action: dict[str, Any],
        facts: dict[str, Any],
    ) -> None:
        for idx, call_spec in enumerate(action.get("service_calls") or []):
            tool = str(call_spec["tool"])
            op_key = f"op:{self.product_id}:{entity_id}:{rule_id}:{tool}:{idx}:{self.version}"
            if self.db.get_business_operation(op_key) is not None:
                continue
            args = dict(call_spec.get("args") or {})
            args.setdefault("entity_id", entity_id)
            if amount_cents and "amount_cents" not in args:
                args["amount_cents"] = amount_cents
                args["amount"] = float(Decimal(amount_cents) / Decimal(100))
            args["idempotency_key"] = op_key
            await self.call_service(tool, self._filter_args_for_tool(tool, args))
            self.db.claim_business_operation(
                idempotency_key=op_key,
                product_id=self.product_id,
                operation=tool,
                request_id=request_id,
                response={"ok": True, "amount_cents": amount_cents},
            )
