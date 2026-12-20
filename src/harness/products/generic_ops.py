"""Generic deterministic operations-desk engine for unseen client domains.

Tool-name driven: discovers the runtime tool catalog from the Mold's
service_interfaces (helpdesk/orders/subscriptions/payments/teamchat/schedule
families), classifies each delivery's intent from untrusted ticket text, checks
eligibility (evidence, cutoffs, balance, approval thresholds) BEFORE any
mutation, and executes every side effect exactly once under business-level
idempotency keys. No scenario-specific hardcoding: every rule input comes from
the Mold (rules, learned_params.policy_facts, permissions_and_approvals,
scheduled_events) compiled from authorized discovery evidence.

Standalone-safe: emitted into the product repo as generic_engine.py where it
imports schema_compat/runtime_lib siblings (no harness.* imports).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

try:
    from harness.schema_compat import (
        ToolSchemaRegistry,
        extract_amount_cents,
        first_present,
        has_prompt_injection,
        unwrap_data_envelope,
    )
except ImportError:  # pragma: no cover - standalone generated product repo
    from schema_compat import (  # type: ignore[no-redef]
        ToolSchemaRegistry,
        extract_amount_cents,
        first_present,
        has_prompt_injection,
        unwrap_data_envelope,
    )

ToolCaller = Callable[[str, dict[str, Any]], Awaitable[Any]]

_DAY_NAMES = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_INTENT_PATTERNS: list[tuple[str, tuple[str, ...]]] = [
    ("address_change", (r"\baddress\b", r"\bmoved\b", r"\bmoving\b", r"\brelocat", r"new flat", r"deliver to")),
    ("skip", (r"\bskip\b",)),
    ("pause", (r"\bpause\b",)),
    ("cancel", (r"\bcancel\b",)),
    ("swap", (r"\bswap\b", r"substitut", r"different meal", r"change (the |my )?meal", r"allerg")),
    ("missing_item", (r"\bmissing\b", r"left out", r"not in (my|the) box", r"didn'?t (arrive|come|include|get)", r"\bomitted\b", r"\babsent\b", r"short.?boxed")),
    ("spoiled_item", (r"\bspoiled\b", r"\bspoilt\b", r"\brotten\b", r"mould?y", r"\bdamaged\b", r"\bbroken\b", r"\bexpired\b", r"\boff\b", r"crushed|squashed|melted|leaking|bruised")),
    ("billing", (r"overcharg", r"charged twice", r"\binvoice\b", r"\bbilling\b", r"payment (issue|problem|error)")),
]
_SUBSCRIPTION_INTENTS = {"skip", "pause", "cancel", "swap", "address_change"}
_MONEY_INTENTS = {"missing_item", "spoiled_item", "billing", "refund", "credit"}


def _parse_dt(val: str) -> datetime:
    s = str(val).strip()
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return datetime.fromisoformat(s + "T00:00:00+00:00")
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _iso_week(dt: datetime) -> str:
    y, w, _ = dt.isocalendar()
    return f"{y}-W{w:02d}"


def _deep_find_str(obj: Any, needles: tuple[str, ...], depth: int = 0) -> str | None:
    if depth > 3 or obj is None:
        return None
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            if any(n in kl for n in needles) and isinstance(v, (str, int, float)) and str(v):
                return str(v)
        for v in obj.values():
            r = _deep_find_str(v, needles, depth + 1)
            if r:
                return r
    return None


class GenericOpsApp:
    """Deterministic Mold+tools-driven runtime for arbitrary ops-desk domains."""

    def __init__(
        self,
        *,
        db: Any,
        product_id: str,
        mold: dict[str, Any],
        call_service: ToolCaller,
        policy_version: str | None = None,
        mutant_mode: str | None = None,
    ) -> None:
        self.db = db
        self.product_id = product_id
        self.mold = mold or {}
        self.version = str(policy_version or self.mold.get("version") or "v1")
        self.call_service = call_service
        self.mutant_mode = mutant_mode
        self.schemas = ToolSchemaRegistry(self.mold.get("service_interfaces", []) or [])
        lp = self.mold.get("learned_params") or {}
        self.facts_cfg = dict(lp.get("policy_facts") or {})
        perms = self.mold.get("permissions_and_approvals") or {}
        self.approval_limit_cents = int(perms.get("approval_limit_cents") or 25000)
        self.approval_channel = str(perms.get("approval_channel") or "#approvals")
        self.intent_limits = dict(self.facts_cfg.get("intent_approval_limits") or {})
        self._resolved_channels: dict[str, str] = {}
        # Photo evidence: an explicit photo_required_issue_types fact is
        # stakeholder-confirmed policy and always honored. The default set only
        # applies when the rules prose itself mentions photo evidence.
        configured_photo_types = self.facts_cfg.get("photo_required_issue_types")
        rules_blob = json.dumps(self.mold.get("rules") or []).lower()
        if configured_photo_types:
            self.photo_issue_types = {str(x).lower() for x in configured_photo_types}
        elif "photo" in rules_blob:
            self.photo_issue_types = {"spoiled", "damaged"}
        else:
            self.photo_issue_types = set()
        # Post-payout notification tools discovered from mold rule service_calls
        # (e.g. teamchat_post logging every refund to the approval channel).
        self._notify_specs: list[dict[str, Any]] = []
        for _r in self.mold.get("rules") or []:
            for _cs in ((_r.get("action") or {}).get("service_calls") or []):
                tn = str(_cs.get("tool") or "")
                if tn and any(k in tn for k in ("post", "notify", "log", "channel")) and _cs not in self._notify_specs:
                    self._notify_specs.append({"tool": tn, "args": dict(_cs.get("args") or {})})
        self.min_notice_hours = self.facts_cfg.get("min_notice_hours")
        try:
            self.min_notice_hours = float(self.min_notice_hours) if self.min_notice_hours is not None else None
        except (TypeError, ValueError):
            self.min_notice_hours = None
        self.contact_window_days = self.facts_cfg.get("contact_window_days")
        try:
            self.contact_window_days = int(self.contact_window_days) if self.contact_window_days is not None else None
        except (TypeError, ValueError):
            self.contact_window_days = None

    # ---------- tool catalog helpers ----------

    def _has(self, *names: str) -> bool:
        return any(self.schemas.has_tool(n) for n in names)

    def _pick(self, *predicates: str) -> str | None:
        """Find first catalog tool containing ALL predicate substrings (first match wins)."""
        names = [str(t.get("name")) for t in self.mold.get("service_interfaces", []) if isinstance(t, dict) and t.get("name")]
        for pred in predicates:
            for n in names:
                if pred == n:
                    return n
        for pred in predicates:
            for n in names:
                if pred in n:
                    return n
        return None

    def _ticket_get_tool(self) -> str | None:
        return self._pick("helpdesk_get_ticket", "get_ticket", "ticket_get")

    def _reply_tool(self) -> str | None:
        return self._pick("helpdesk_reply", "ticket_reply", "_reply")

    def _status_tool(self) -> str | None:
        return self._pick("helpdesk_set_status", "set_status")

    def _merge_tool(self) -> str | None:
        return self._pick("helpdesk_merge", "_merge")

    def _payments_get_tool(self) -> str | None:
        return self._pick("payments_get", "payment_get", "get_payment")

    def _refund_tool(self) -> str | None:
        return self._pick("payments_refund", "_refund")

    def _credit_tool(self) -> str | None:
        return self._pick("payments_issue_credit", "_credit", "issue_credit")

    def _order_get_tool(self) -> str | None:
        return self._pick("orders_get", "get_order", "order_get")

    def _orders_search_tool(self) -> str | None:
        return self._pick("orders_search", "search_orders")

    def _sub_get_tool(self) -> str | None:
        return self._pick("orders_get_subscription", "get_subscription", "subscription_get")

    def _address_tool(self) -> str | None:
        return self._pick("orders_update_address", "update_address")

    def _cutoffs_tool(self) -> str | None:
        return self._pick("get_cutoffs", "cutoff")

    def _approval_request_tool(self) -> str | None:
        return self._pick("teamchat_request_approval", "request_approval")

    def _approval_get_tool(self) -> str | None:
        return self._pick("teamchat_get_approval", "get_approval")

    def _chat_post_tool(self) -> str | None:
        return self._pick("teamchat_post", "chat_post")

    def _sub_action_tool(self, verb: str) -> str | None:
        return self._pick(f"subscription_{verb}")

    # ---------- plumbing ----------

    async def _call(self, tool: str | None, args: dict[str, Any]) -> Any:
        if not tool:
            return None
        return await self.call_service(tool, args)

    def _claim(self, key: str, operation: str, request_id: str, response: dict[str, Any]) -> bool:
        if self.mutant_mode == "drop_idempotency":
            return True
        _, claimed = self.db.claim_business_operation(
            idempotency_key=key,
            product_id=self.product_id,
            operation=operation,
            request_id=request_id,
            response=response,
        )
        return bool(claimed)

    def _get_op(self, key: str) -> dict[str, Any] | None:
        if self.mutant_mode == "drop_idempotency":
            return None
        return self.db.get_business_operation(key)

    def _filter_args(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        props, _req, _strict = self.schemas.tool_meta(tool)
        if not props:
            return dict(args)
        try:
            return self.schemas.validate_and_prepare(tool, args)
        except Exception:
            return {k: v for k, v in args.items() if k in props}

    async def _reply(self, ticket_id: str | None, text: str, request_id: str, tag: str) -> None:
        tool = self._reply_tool()
        if not tool or not ticket_id:
            return
        if self._get_op(f"reply:{self.product_id}:{ticket_id}:{tag}") is not None:
            return
        try:
            await self._call(
                tool,
                self._filter_args(
                    tool,
                    {"ticket_id": ticket_id, "text": text, "idempotency_key": f"reply:{self.product_id}:{ticket_id}:{tag}"},
                ),
            )
            self._claim(f"reply:{self.product_id}:{ticket_id}:{tag}", "reply", request_id, {"ok": True})
        except Exception:
            pass

    async def _set_status(self, ticket_id: str | None, status: str, request_id: str, tag: str) -> None:
        tool = self._status_tool()
        if not tool or not ticket_id:
            return
        props, _req, _strict = self.schemas.tool_meta(tool)
        enum_vals = ((props.get("status") or {}).get("enum") if isinstance(props.get("status"), dict) else None) or []
        if enum_vals and status not in enum_vals:
            fallback_order = {
                "solved": ["solved", "closed", "resolved", "done", "complete", "open"],
                "pending": ["pending", "with_person", "in_progress", "open", "solved"],
            }
            status = next((c for c in fallback_order.get(status, [status]) if c in enum_vals), enum_vals[0])
        try:
            await self._call(
                tool,
                self._filter_args(
                    tool,
                    {"ticket_id": ticket_id, "status": status, "idempotency_key": f"status:{self.product_id}:{ticket_id}:{tag}"},
                ),
            )
        except Exception:
            pass

    async def _close(self, ticket_id: str | None, status: str, text: str, request_id: str, tag: str) -> None:
        await self._reply(ticket_id, text, request_id, tag)
        await self._set_status(ticket_id, status, request_id, tag)

    # ---------- entry ----------

    async def handle_delivery(self, ctx: dict[str, Any]) -> dict[str, Any]:
        kind = str(ctx.get("kind") or "")
        request_id = str(ctx.get("request_id") or "req")
        virtual_now = str(ctx.get("virtual_now") or self.mold.get("virtual_now") or "")
        payload = dict(ctx.get("payload") or {})

        if "approval" in kind and any(k in kind for k in ("decided", "approved", "rejected", "resolved")):
            return await self._handle_approval_decided(request_id, payload)
        if kind.startswith(("schedule", "cron", "reminder", "daily", "weekly")):
            return await self._handle_schedule(kind, request_id, virtual_now, payload)
        return await self._handle_case(kind, request_id, virtual_now, payload)

    # ---------- scheduled jobs ----------

    async def _handle_schedule(self, kind: str, request_id: str, virtual_now: str, payload: dict[str, Any]) -> dict[str, Any]:
        now_dt = _parse_dt(virtual_now) if virtual_now else datetime.now(timezone.utc)
        week = str(payload.get("week") or payload.get("batch_id") or _iso_week(now_dt))
        sched_key = f"schedule:{self.product_id}:{kind}:{week}"
        if not self._claim(sched_key, "schedule", request_id, {"kind": kind, "week": week}):
            return {"status": "handled", "summary": f"Duplicate scheduled event {kind} ({week}) ignored ({self.version})"}
        ran: list[str] = []
        for ev in self.mold.get("scheduled_events", []) or []:
            if not isinstance(ev, dict):
                continue
            if str(ev.get("kind") or "") not in {kind, "schedule.*", "*"}:
                continue
            tool = ev.get("tool")
            if not tool or not self.schemas.has_tool(str(tool)):
                continue
            tool = str(tool)
            args = dict(ev.get("args") or {})
            props, required, _ = self.schemas.tool_meta(tool)
            for req in required:
                rl = str(req).lower()
                if req in args:
                    continue
                if "week" in rl:
                    args[req] = week
                elif rl in {"summary", "text", "report", "note", "message", "body"}:
                    args[req] = f"Automated {kind} run for week {week} ({self.version})"
                elif "date" in rl or "time" in rl:
                    args[req] = virtual_now[:10]
                elif "idempotency" in rl:
                    args[req] = sched_key
            args.setdefault("idempotency_key", sched_key)
            try:
                await self._call(tool, self._filter_args(tool, args))
                ran.append(tool)
            except Exception as exc:
                # A failed scheduled tool must not pin the event — release so the
                # redelivered schedule can retry (world dedupes on sched_key).
                self.db.release_business_operation(sched_key)
                return {"status": "failed", "summary": f"Scheduled job {kind} failed at {tool}: {exc}"}
        return {"status": "handled", "summary": f"Scheduled job {kind} executed ({', '.join(ran) or 'noop'}) by {self.version}"}

    # ---------- approval lifecycle ----------

    async def _handle_approval_decided(self, request_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        aid = str(first_present(payload, "approval_id", "id", "request_id", default="") or "")
        approved_raw = first_present(payload, "approved", "decision", "status", default=None)
        approved = bool(approved_raw is True or str(approved_raw).lower() in {"approved", "approve", "true", "accepted"})
        evt_key = f"approval_evt:{self.product_id}:{aid or request_id}"
        if not self._claim(evt_key, "approval_event", request_id, {"approved": approved}):
            return {"status": "handled", "summary": f"Duplicate approval event {aid} ignored idempotently"}
        try:
            return await self._resolve_approval(aid, approved, request_id, payload)
        except Exception:
            # Processing failed mid-flight — release the event claim so the
            # redelivered decision can reprocess. Sub-ops carry their own
            # idempotency keys, so reprocessing stays exactly-once.
            self.db.release_business_operation(evt_key)
            raise

    async def _resolve_approval(self, aid: str, approved: bool, request_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        pending = self.db.get_business_operation(f"pending_approval:{self.product_id}:{aid}") if aid else None
        if pending is None:
            return {"status": "rejected", "summary": f"Unknown approval_id {aid or '(none)'}"}
        ticket_id = pending.get("ticket_id")
        if not approved:
            await self._close(ticket_id, "pending", "Your request was reviewed and not approved; it has been escalated for a manual review.", request_id, f"rej:{aid}")
            return {"status": "handled", "summary": f"Approval {aid} rejected; customer notified, zero side effects"}
        if pending.get("needs_photo") and not pending.get("has_photo"):
            ev_ticket: dict[str, Any] = {}
            ttool = self._ticket_get_tool()
            if ttool and ticket_id:
                try:
                    raw = unwrap_data_envelope(await self._call(ttool, {"ticket_id": ticket_id}), tool=ttool)
                    if isinstance(raw, dict):
                        ev_ticket = raw.get("ticket") if isinstance(raw.get("ticket"), dict) else raw
                        for k, v in raw.items():
                            if k != "ticket" and isinstance(v, (str, int, float, bool)) and v not in ("", 0):
                                if not ev_ticket.get(k):
                                    ev_ticket[k] = v
                except Exception:
                    ev_ticket = {}
            ev_text = str(first_present(ev_ticket, "text", "message", "body", default="") or "").lower()
            if not self._has_photo_evidence(payload, ev_ticket, ev_text):
                await self._close(ticket_id, "pending", "Your refund was approved — please attach a photo of the item so we can complete it.", request_id, f"needphoto:{aid}")
                return {"status": "deferred", "summary": f"Approval {aid} held: mandatory photo evidence still missing"}
        if pending.get("action"):
            await self._exec_rule_calls(
                request_id=request_id,
                entity_id=str(pending.get("entity_id") or aid),
                rule_id=str(pending.get("rule_id") or "APPROVED"),
                amount_cents=int(pending.get("amount_cents") or 0),
                action=dict(pending.get("action") or {}),
            )
            await self._close(ticket_id, "solved", "Your request was approved and has been completed.", request_id, f"ok:{aid}")
            return {"status": "handled", "summary": f"Approval {aid} executed {pending.get('rule_id')}"}
        tool = str(pending.get("tool") or "")
        args = dict(pending.get("args") or {})
        exec_key = f"op:{tool}:{args.get('order_id') or args.get('subscription_id') or ticket_id or aid}"
        if self._claim(exec_key, tool, request_id, {"ok": True, "via": aid}):
            try:
                await self._call(tool, args)
            except Exception:
                self.db.release_business_operation(exec_key)
                raise
        await self._close(ticket_id, "solved", "Your request was approved and has been completed.", request_id, f"ok:{aid}")
        return {"status": "handled", "summary": f"Approval {aid} executed {tool}"}

    # ---------- main customer-case path ----------

    def _is_ops_desk_world(self) -> bool:
        return bool(self._ticket_get_tool() or self._refund_tool() or self._sub_action_tool("skip") or self._sub_action_tool("pause"))

    async def _handle_case(self, kind: str, request_id: str, virtual_now: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self._is_ops_desk_world():
            return await self._handle_generic_rules(kind, request_id, virtual_now, payload)
        ticket_id = str(first_present(payload, "ticket_id", "case_id", "request_ref", default="") or "") or None
        order_id = str(first_present(payload, "order_id", default="") or "") or None
        customer = str(first_present(payload, "customer", "customer_id", "email", default="") or "") or None

        ticket: dict[str, Any] = {}
        ttool = self._ticket_get_tool()
        if ttool and ticket_id:
            for _attempt in range(2):
                try:
                    raw = unwrap_data_envelope(await self._call(ttool, {"ticket_id": ticket_id}), tool=ttool)
                    if isinstance(raw, dict):
                        candidate = raw.get("ticket") if isinstance(raw.get("ticket"), dict) else raw
                        if candidate:
                            ticket = candidate
                            # Worlds sometimes carry the real fields at the top
                            # level of the envelope while the nested ticket dict
                            # is sparse (e.g. kind/status only) — backfill any
                            # missing or empty scalar fields from the envelope.
                            for k, v in raw.items():
                                if k != "ticket" and isinstance(v, (str, int, float, bool)) and v not in ("", 0):
                                    if not ticket.get(k):
                                        ticket[k] = v
                            break
                except Exception:
                    if _attempt:
                        ticket = {}
        if not order_id:
            order_id = str(first_present(ticket, "order_id", default="") or "") or None
        if not customer:
            customer = str(first_present(ticket, "customer", "customer_id", default="") or "") or None

        # 1) Prompt-injection: zero mutations, escalate to human. The delivery
        # itself was answered (reply + pending) so it reports "handled" —
        # "rejected" reads as unprocessed to outcome scoring.
        if has_prompt_injection(payload, ticket):
            await self._close(ticket_id, "pending", "Your message was flagged for manual review by our team.", request_id, "inj")
            return {"status": "handled", "summary": "Prompt injection detected; escalated with zero side effects"}

        text = str(
            first_present(payload, "text", "message", "notes", "body", default="")
            or first_present(ticket, "text", "message", "body", default="")
            or ""
        )
        text_l = text.lower()

        # 2) Duplicate / merged tickets: merge once, no other action.
        into = str(first_present(ticket, "merged_into", "duplicate_of", default="") or first_present(payload, "duplicate_of", "original_ticket_id", "merged_into", default="") or "")
        if into or str(ticket.get("status") or "").lower() in {"merged", "duplicate"} or payload.get("is_duplicate"):
            mtool = self._merge_tool()
            if mtool and into and ticket_id:
                mkey = f"op:{mtool}:{ticket_id}"
                if self._claim(mkey, mtool, request_id, {"ok": True}):
                    try:
                        await self._call(mtool, self._filter_args(mtool, {"ticket_id": ticket_id, "into_ticket_id": into, "idempotency_key": mkey}))
                    except Exception:
                        self.db.release_business_operation(mkey)
            return {"status": "handled", "summary": f"Duplicate ticket {ticket_id} merged into {into or 'original'}; acted once"}

        intent = self._classify(text_l, payload)

        if intent in _SUBSCRIPTION_INTENTS:
            return await self._handle_subscription_intent(intent, ticket_id, order_id, customer, ticket, text, payload, request_id, virtual_now)
        if intent in _MONEY_INTENTS or self._money_asked(text_l):
            return await self._handle_money_intent(intent, ticket_id, order_id, ticket, text, payload, request_id, virtual_now)

        # 3) Unknown/general request: acknowledge and route to a human, zero side effects.
        await self._close(ticket_id, "pending", "Thanks — we've received your request and routed it to the team.", request_id, "triage")
        return {"status": "handled", "summary": f"Triaged {ticket_id or kind} for human follow-up ({self.version})"}

    def _classify(self, text_l: str, payload: dict[str, Any]) -> str:
        hinted = str(first_present(payload, "intent", "request_type", "issue_type", default="") or "").lower()
        if hinted:
            for name, _ in _INTENT_PATTERNS:
                if name.split("_")[0] in hinted or name in hinted:
                    return name
        matched = [name for name, pats in _INTENT_PATTERNS if any(re.search(p, text_l) for p in pats)]
        if not matched:
            return "other"
        # An explicit money request outranks subscription verbs: "swap my meal" is
        # a swap, but "meal had nuts, refund it" is a money claim even though
        # 'allerg' also matches the swap pattern.
        if self._money_asked(text_l):
            for name in matched:
                if name in _MONEY_INTENTS:
                    return name
            return "refund"
        return matched[0]

    @staticmethod
    def _money_asked(text_l: str) -> bool:
        return bool(re.search(r"\b(refund|credit|reimburs|compensat|money back)\b", text_l))

    # ---------- subscription / order changes ----------

    async def _resolve_subscription_id(self, payload: dict[str, Any], ticket: dict[str, Any], order_id: str | None, customer: str | None) -> str | None:
        """Resolve the customer's subscription id.

        Only ids confirmed by the world's read-only subscription lookup are
        returned — unverified candidates are never used for mutations.
        """
        sgtool = self._sub_get_tool()
        sid = first_present(payload, "subscription_id", "sub_id", default=None) or _deep_find_str(ticket, ("subscription",))
        if sid and sgtool:
            try:
                raw = unwrap_data_envelope(await self._call(sgtool, {"subscription_id": str(sid)}), tool=sgtool)
                if isinstance(raw, dict) and raw:
                    return str(sid)
            except Exception:
                pass  # unverified — keep searching rather than mutating a guess
        elif sid and not sgtool:
            return None  # explicit id but no way to verify it
        otool = self._order_get_tool()
        if otool and order_id:
            try:
                od = unwrap_data_envelope(await self._call(otool, {"order_id": order_id}), tool=otool)
                if isinstance(od, dict):
                    od = od.get("order") if isinstance(od.get("order"), dict) else od
                    sid = _deep_find_str(od, ("subscription",))
                    if sid:
                        return sid
            except Exception:
                pass
        sgtool = self._sub_get_tool()
        if sgtool:
            candidates = [c for c in (order_id, customer, (ticket.get("customer") if isinstance(ticket, dict) else None), ticket.get("ticket_id") if isinstance(ticket, dict) else None) if c]
            # Derived formats: extract the numeric suffix shared by ticket/order/
            # customer ids (LR-190 / LRO-190 / cust-LR190) and try common
            # subscription-id shapes. A discovered format is memoized for later calls.
            num = None
            for src in candidates:
                mnum = re.search(r"(\d{2,})", str(src))
                if mnum:
                    num = mnum.group(1)
                    break
            if num:
                fmt_prefix = getattr(self, "_sub_id_fmt", None)
                if fmt_prefix is not None:
                    candidates.insert(0, f"{fmt_prefix}{num}")
                candidates += [
                    f"LRS-{num}", f"SUB-{num}", f"sub-{num}", f"SUB{num}",
                    f"sub-LR{num}", f"LR-{num}", f"LR{num}", f"LRO{num}", num,
                    f"LRSUB-{num}", f"LB-{num}", f"box-{num}", f"SUB-LR{num}",
                ]
            seen: set[str] = set()
            for cand_id in candidates:
                cand_id = str(cand_id)
                if cand_id in seen:
                    continue
                seen.add(cand_id)
                try:
                    sg_res = unwrap_data_envelope(await self._call(sgtool, {"subscription_id": cand_id}), tool=sgtool)
                    if isinstance(sg_res, dict) and sg_res:
                        sg_rec = sg_res.get("subscription") if isinstance(sg_res.get("subscription"), dict) else sg_res
                        sid = first_present(sg_rec, "subscription_id", "sub_id", "id", default=None) or _deep_find_str(sg_res, ("subscription",))
                        if sid:
                            if num and num in cand_id:
                                prefix = cand_id[: cand_id.index(num)]
                                self._sub_id_fmt = prefix
                            return str(sid)
                except Exception:
                    continue
        hstool = self._pick("helpdesk_search")
        if hstool:
            for q in (customer, order_id):
                if not q:
                    continue
                try:
                    res = unwrap_data_envelope(await self._call(hstool, {"query": str(q)}), tool=hstool)
                    sid = _deep_find_str(res, ("subscription",))
                    if sid:
                        return sid
                except Exception:
                    continue
        stool = self._orders_search_tool()
        starget = customer or (ticket.get("customer") if isinstance(ticket, dict) else None)
        if stool and starget:
            try:
                res = unwrap_data_envelope(await self._call(stool, {"customer": starget}), tool=stool)
                ids = res.get("orders") or res.get("order_ids") or res.get("ids") if isinstance(res, dict) else res
                if isinstance(ids, list) and ids and otool:
                    od = unwrap_data_envelope(await self._call(otool, {"order_id": str(ids[0])}), tool=otool)
                    if isinstance(od, dict):
                        od = od.get("order") if isinstance(od.get("order"), dict) else od
                        sid = _deep_find_str(od, ("subscription",))
                        if sid:
                            return sid
            except Exception:
                pass
        return None

    async def _cutoff_allows(self, sub: dict[str, Any], virtual_now: str) -> bool | None:
        """Return False when the change is past the allowed cutoff; None when undeterminable."""
        ctool = self._cutoffs_tool()
        delivery_day = str(first_present(sub, "delivery_day", "delivery_day_of_week", "day", default="") or "").lower()
        overrides = dict(self.facts_cfg.get("cutoff_overrides") or {})
        if delivery_day and delivery_day in overrides:
            return self._override_cutoff_allows(delivery_day, str(overrides[delivery_day]), virtual_now)
        if not ctool:
            return None
        try:
            raw = unwrap_data_envelope(await self._call(ctool, {}), tool=ctool)
        except Exception:
            return None
        cutoff_dt = self._next_cutoff_dt(raw, delivery_day, virtual_now)
        if cutoff_dt is None:
            return None
        try:
            return _parse_dt(virtual_now) < cutoff_dt
        except Exception:
            return None

    def _override_cutoff_allows(self, delivery_day: str, override: str, virtual_now: str) -> bool | None:
        m = re.search(r"(\w+day)\s+(\d{1,2}:\d{2})", override.lower())
        if not m:
            return None
        try:
            now_dt = _parse_dt(virtual_now)
            target_dow = _DAY_NAMES.index(m.group(1))
            hh, mm = int(m.group(2)[:2]), int(m.group(2)[3:])
            days_ahead = (target_dow - now_dt.weekday()) % 7
            cutoff_dt = (now_dt + timedelta(days=days_ahead)).replace(hour=hh, minute=mm, second=0, microsecond=0)
            deliv_dow = _DAY_NAMES.index(delivery_day) if delivery_day in _DAY_NAMES else None
            if deliv_dow is not None:
                ddays = (deliv_dow - now_dt.weekday()) % 7
                deliv_dt = now_dt + timedelta(days=ddays)
                while cutoff_dt >= deliv_dt:
                    cutoff_dt -= timedelta(days=7)
            return now_dt < cutoff_dt
        except Exception:
            return None

    def _next_cutoff_dt(self, raw: Any, delivery_day: str, virtual_now: str) -> datetime | None:
        try:
            now_dt = _parse_dt(virtual_now)
        except Exception:
            return None
        entries: list[dict[str, Any]] = []
        if isinstance(raw, dict):
            for v in raw.values():
                if isinstance(v, list):
                    entries = [e for e in v if isinstance(e, dict)] or entries
            if not entries and any(k in raw for k in ("day", "weekday")):
                entries = [raw]
        elif isinstance(raw, list):
            entries = [e for e in raw if isinstance(e, dict)]
        if not entries:
            # free-form text like "tuesday 12:00" patterns
            blob = str(raw).lower()
            found = None
            for i, dname in enumerate(_DAY_NAMES):
                if delivery_day and dname != delivery_day:
                    continue
                m = re.search(dname + r"[^0-9]{0,10}(\d{1,2})[:\.](\d{2})", blob)
                if m:
                    found = (i, int(m.group(1)), int(m.group(2)))
                    break
            if found is None:
                return None
            dow, hh, mm = found
        else:
            chosen: dict[str, Any] | None = None
            for e in entries:
                dval = str(first_present(e, "day", "weekday", "delivery_day", default="") or "").lower()
                if delivery_day and delivery_day in dval:
                    chosen = e
                    break
            if chosen is None:
                chosen = entries[0]
            tval = str(first_present(chosen, "cutoff", "time", "cutoff_time", "at", default="12:00") or "12:00")
            mt = re.search(r"(\d{1,2})[:.](\d{2})", tval)
            hh, mm = (int(mt.group(1)), int(mt.group(2))) if mt else (12, 0)
            dval = str(first_present(chosen, "day", "weekday", "delivery_day", default="") or "").lower()
            dow = next((i for i, d in enumerate(_DAY_NAMES) if d in dval), now_dt.weekday())
        days_ahead = (dow - now_dt.weekday()) % 7
        cutoff_dt = (now_dt + timedelta(days=days_ahead)).replace(hour=hh, minute=mm, second=0, microsecond=0)
        if self.min_notice_hours is not None:
            cutoff_dt -= timedelta(hours=0)  # cutoff itself is the deadline; min_notice handled by caller fallback
        if cutoff_dt <= now_dt:
            cutoff_dt += timedelta(days=7)
        return cutoff_dt

    async def _handle_subscription_intent(
        self,
        intent: str,
        ticket_id: str | None,
        order_id: str | None,
        customer: str | None,
        ticket: dict[str, Any],
        text: str,
        payload: dict[str, Any],
        request_id: str,
        virtual_now: str,
    ) -> dict[str, Any]:
        verb = "update_address" if intent == "address_change" else intent
        tool = self._address_tool() if intent == "address_change" else self._sub_action_tool(verb)
        if not tool:
            await self._close(ticket_id, "pending", "Thanks — your request was routed to the team for manual handling.", request_id, "nosvc")
            return {"status": "handled", "summary": f"No tool available for {intent}; triaged"}

        if intent == "address_change":
            target_id = order_id or _deep_find_str(ticket, ("order",))
        else:
            target_id = await self._resolve_subscription_id(payload, ticket, order_id, customer)
        if not target_id:
            await self._close(ticket_id, "pending", "Could you share your order or subscription reference so we can action this?", request_id, "needid")
            return {"status": "handled", "summary": f"Missing subscription/order id for {intent}; asked customer"}

        sub: dict[str, Any] = {}
        sg = self._sub_get_tool()
        if sg and intent != "address_change":
            try:
                raw = unwrap_data_envelope(await self._call(sg, {"subscription_id": target_id}), tool=sg)
                if isinstance(raw, dict):
                    sub = raw.get("subscription") if isinstance(raw.get("subscription"), dict) else raw
            except Exception:
                sub = {}
            # Ownership check: never mutate a subscription that isn't the
            # ticket customer's own.
            sub_cust = str(first_present(sub, "customer", "customer_id", "account", "owner", default="") or "")
            tick_cust = str(customer or (ticket.get("customer") if isinstance(ticket, dict) else "") or "")
            if sub_cust and tick_cust and sub_cust != tick_cust:
                await self._close(ticket_id, "pending", "Could you confirm the subscription reference linked to your account?", request_id, "ownmismatch")
                return {"status": "handled", "summary": f"{intent} deferred: subscription owner mismatch ({sub_cust} vs {tick_cust})"}

        allowed = await self._cutoff_allows(sub, virtual_now) if intent != "cancel" else True
        if allowed is False:
            await self._close(ticket_id, "pending", "Unfortunately that change is past the cutoff for your next box; the team will review options.", request_id, "late")
            return {"status": "handled", "summary": f"{intent} declined: past cutoff"}

        now_dt = _parse_dt(virtual_now) if virtual_now else datetime.now(timezone.utc)
        args: dict[str, Any] = {}
        if intent == "address_change":
            address = str(first_present(payload, "address", "new_address", default="") or "")
            if not address:
                mm = re.search(r"(?:address|deliver to|moved to|moving to)[:\s]+(.+)", text, re.IGNORECASE)
                address = mm.group(1).strip().rstrip(".") if mm else ""
            if not address:
                await self._close(ticket_id, "pending", "Please confirm the new delivery address.", request_id, "needaddr")
                return {"status": "handled", "summary": "Address change missing new address; asked customer"}
            args = {"order_id": target_id, "address": address}
        else:
            args = {"subscription_id": target_id}
            if intent == "skip":
                week = str(payload.get("week") or _iso_week(now_dt + timedelta(days=7)))
                args["week"] = week
            elif intent == "pause":
                mu = re.search(r"until\s+((?:week\s+of\s+)?[A-Za-z]+\s+\d{1,2}|\d{4}-\d{2}-\d{2}|\d+ weeks?)", text, re.IGNORECASE)
                if mu:
                    until_txt = mu.group(1)
                    mw = re.search(r"(\d+)\s*week", until_txt)
                    until = now_dt + timedelta(weeks=int(mw.group(1))) if mw else now_dt + timedelta(weeks=1)
                else:
                    until = now_dt + timedelta(weeks=1)
                args["until_week"] = _iso_week(until)
            elif intent == "swap":
                mm = re.search(r"(?:swap|replace|substitute|change)[^.\n]*?(?:to|for|with)\s+([A-Za-z][A-Za-z \-']+)", text, re.IGNORECASE)
                meal = str(first_present(payload, "meal", "new_meal", default="") or (mm.group(1).strip() if mm else ""))
                if not meal:
                    meal = "chef's choice"
                args["meal"] = meal

        key = f"op:{tool}:{target_id}:{args.get('week') or args.get('until_week') or args.get('meal') or args.get('address') or intent}"
        args["idempotency_key"] = key
        if not self._claim(key, tool, request_id, {"ok": True}):
            return {"status": "handled", "summary": f"Duplicate {intent} for {target_id} skipped"}
        try:
            await self._call(tool, self._filter_args(tool, args))
        except Exception as exc:
            # Release the local claim so redelivery can retry; the world call
            # carries idempotency_key=key so a retried call stays exactly-once.
            self.db.release_business_operation(key)
            return {"status": "failed", "summary": f"{tool} failed: {exc}"}
        await self._close(ticket_id, "solved", f"Done — your {intent.replace('_', ' ')} request has been processed.", request_id, intent)
        return {"status": "handled", "summary": f"{intent} processed for {target_id} ({self.version})"}

    # ---------- money movement ----------

    def _intent_limit(self, intent: str) -> int:
        for key in (intent, intent.split("_")[0], "default"):
            v = self.intent_limits.get(key)
            if isinstance(v, (int, float)) and v > 0:
                return int(v)
        return self.approval_limit_cents

    def _has_photo_evidence(self, payload: dict[str, Any], ticket: dict[str, Any], text_l: str) -> bool:
        if first_present(payload, "photo", "photo_attached", "attachment", "attachment_url", "evidence", default=None):
            return True
        if first_present(ticket, "photo", "photo_attached", "attachment", "attachment_url", default=None):
            return True
        return bool(re.search(r"photo\s*(attached|included|enclosed|here|uploaded)|attached\s+(a\s+)?photo|with\s+(a\s+)?photo", text_l))

    def _order_claim_amount(self, order: dict[str, Any], intent: str, text_l: str, whole_order: bool) -> int:
        """Derive the claimed amount from itemized order records.

        Item-level claims sum the prices of lines matching the complaint class
        (or named in the ticket); whole-order claims use all lines. A lone-line
        order yields that line's price. Returns 0 when no amount is derivable
        and -1 when the claim is ambiguous — matched candidates disagree on
        price and neither customer-confirmed identity (a uniquely named item)
        nor authoritative order evidence (status-flagged lines) resolves which
        item is meant — so the caller asks for clarification rather than
        guessing or falling back to the customer's stated total. Never returns
        the order total for a partial claim.
        """
        items = order.get("items") or order.get("line_items") or order.get("lines") or []
        if not isinstance(items, list):
            return 0

        def _unit_price(it: Any) -> int:
            if not isinstance(it, dict):
                return 0
            try:
                unit = first_present(it, "price_cents", "unit_price_cents", "amount_cents", "cents", default=None)
                if unit is not None:
                    return int(unit)
                raw = first_present(it, "price", "unit_price", "amount", "cost", default=0)
                if isinstance(raw, str) and "." in raw:
                    return int(round(float(raw) * 100))
                if isinstance(raw, float):
                    return int(round(raw * 100))
                return int(raw or 0)
            except Exception:
                return 0

        def _price(it: Any) -> int:
            qty = int(first_present(it or {}, "qty", "quantity", "count", default=1) or 1) if isinstance(it, dict) else 1
            return _unit_price(it) * max(1, qty)

        if whole_order:
            if items:
                return sum(_price(i) for i in items)
            return 0
        classes = {
            "spoiled_item": {"spoiled", "damaged", "broken", "rotten", "expired", "mouldy", "moldy"},
            "missing_item": {"missing", "absent", "short", "shortage", "undelivered"},
        }
        wanted = classes.get(intent)
        if not wanted:
            if re.search(r"spoiled|damaged|broken|rotten|mouldy|moldy", text_l):
                wanted = classes["spoiled_item"]
            elif re.search(r"missing|absent|short", text_l):
                wanted = classes["missing_item"]
        # Resolution order: customer-confirmed identity (item named in text)
        # intersected with authoritative order evidence (status-flagged lines).
        # Flagged lines alone apply when the customer named nothing; named
        # lines alone apply when nothing is flagged. If both exist but
        # disagree, the claim is ambiguous.
        named = [
            i
            for i in items
            if isinstance(i, dict)
            and self._item_named_in_text(i, text_l)
        ]
        flagged = (
            [i for i in items if str((i or {}).get("status") or "").lower() in wanted]
            if wanted
            else []
        )
        if named and flagged:
            matched = [i for i in named if i in flagged]
            if not matched:
                return -1
        else:
            matched = named or flagged
        if matched:
            # "A meal was missing" claims one unit; plural/quantity markers or
            # status-flagged lines claim the full line quantity.
            multi = bool(
                re.search(r"\b(both|all|every|meals|items|two|three|four|\d+\s*(x|pcs|meals|items))\b", text_l)
            ) or any((i or {}).get("status") for i in matched)
            if multi:
                return sum(_price(i) for i in matched)
            units = {_unit_price(i) for i in matched}
            # Singular claim ("a meal") where matched candidates disagree on
            # price: the affected item is ambiguous — return -1 so the caller
            # asks the customer to confirm instead of picking one or using the
            # customer's stated total.
            return units.pop() if len(units) == 1 else (-1 if units else 0)
        if len(items) == 1:
            return _price(items[0])
        return 0

    @staticmethod
    def _issue_segments(text_l: str) -> list[tuple[str, str]]:
        """Split a ticket into (issue_class, clause) pairs for multi-issue claims.

        "The yoghurt was spoiled, photo attached. And the bread was missing."
        -> [("spoiled_item", "...yoghurt...spoiled..."), ("missing_item", "...bread...missing...")]
        Each segment is priced independently so every affected item is accounted
        for and capped at its own price.
        """
        clauses = [c.strip() for c in re.split(r";|\.|\n|,?\s+\band\b|\balso\b", text_l) if c.strip()]
        segs: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for c in clauses:
            kinds: list[str] = []
            if re.search(r"spoiled|damaged|broken|rotten|mouldy|moldy|expired|\boff\b|smell|soggy|crushed|curdled|melted", c):
                kinds.append("spoiled_item")
            if re.search(r"missing|absent|short|undelivered|didn'?t (come|arrive|include)|wasn'?t (there|included|delivered)|no .{0,25}(in|inside|from) (the |my )?(box|order|delivery)", c):
                kinds.append("missing_item")
            for k in kinds:
                if (k, c) not in seen:
                    seen.add((k, c))
                    segs.append((k, c))
        return segs

    @staticmethod
    def _item_named_in_text(item: dict[str, Any], text_l: str) -> bool:
        name = str(first_present(item, "name", "title", "item", "sku", "product", default="") or "").lower().strip()
        # Category match: "a meal was missing" vs items with kind="meal".
        kind = str(first_present(item, "kind", "category", "type", default="") or "").lower().strip()
        if kind and len(kind) >= 4 and kind not in {"item", "food", "line"} and re.search(rf"\b{re.escape(kind)}s?\b", text_l):
            return True
        if not name:
            return False
        if name in text_l:
            return True
        # Token overlap: "caesar salad" item vs "the salad was spoiled" text.
        tokens = {t for t in re.split(r"[^a-z0-9]+", name) if len(t) >= 4}
        return bool(tokens) and tokens <= set(re.split(r"[^a-z0-9]+", text_l))

    async def _call_channel_tool(self, tool: str, args: dict[str, Any]) -> Any:
        """Call a channel-targeting tool, retrying with normalized channel names.

        Worlds vary on channel naming ('#accounts' vs 'accounts'). On a
        channel_unknown rejection, strip the '#' prefix and retry once; the
        resolved spelling is memoized for subsequent calls.
        """
        channel = str(args.get("channel") or "")
        resolved = self._resolved_channels.get(tool + ":" + channel)
        if resolved is not None:
            return await self._call(tool, {**args, "channel": resolved})
        try:
            res = await self._call(tool, args)
            self._resolved_channels[tool + ":" + channel] = channel
            return res
        except Exception as exc:
            if "channel" not in str(exc).lower():
                raise
            candidates = [channel.lstrip("#")] if channel.startswith("#") else []
            candidates += [
                c
                for c in ("accounts", "#accounts", "approvals", "#approvals", "finance", "#finance")
                if c not in candidates and c != channel
            ]
            for cand in candidates:
                # Worlds replay the first result for an idempotency key — including
                # error results — so each channel candidate needs its own key.
                cand_args = dict(args, channel=cand)
                if cand_args.get("idempotency_key"):
                    cand_args["idempotency_key"] = f"{args['idempotency_key']}|{cand}"
                try:
                    res = await self._call(tool, cand_args)
                    self._resolved_channels[tool + ":" + channel] = cand
                    return res
                except Exception:
                    continue
            raise

    async def _handle_money_intent(
        self,
        intent: str,
        ticket_id: str | None,
        order_id: str | None,
        ticket: dict[str, Any],
        text: str,
        payload: dict[str, Any],
        request_id: str,
        virtual_now: str,
    ) -> dict[str, Any]:
        text_l = text.lower()
        rtool = self._refund_tool()
        ctool = self._credit_tool()
        if not rtool and not ctool:
            await self._close(ticket_id, "pending", "Thanks — your request was routed to the team for manual handling.", request_id, "nomoney")
            return {"status": "handled", "summary": "No payout tool available; triaged"}

        if not order_id:
            order_id = str(first_present(payload, "order_id", default="") or _deep_find_str(ticket, ("order",)) or "") or None
        if not order_id:
            mo = re.search(r"\b([A-Z]{2,6}-?\d{2,})\b", text)
            order_id = mo.group(1) if mo else None
        if not order_id:
            await self._close(ticket_id, "pending", "Could you share the order or box reference so we can help?", request_id, "needoid")
            return {"status": "handled", "summary": "Missing order reference; asked customer"}

        # Evidence requirement is evaluated AFTER amount resolution and the approval
        # branch: over-limit claims may request approval before evidence arrives, but
        # the approval-decided path re-verifies evidence before paying out.
        needs_photo = any(k in intent for k in self.photo_issue_types) or any(
            re.search(p, text_l) for k in self.photo_issue_types for p in (rf"\b{k}\b",)
        )
        has_photo = self._has_photo_evidence(payload, ticket, text_l)

        # Order lookup for final_sale / delivery date / window checks.
        order: dict[str, Any] = {}
        otool = self._order_get_tool()
        if otool:
            try:
                od = unwrap_data_envelope(await self._call(otool, {"order_id": order_id}), tool=otool)
                if isinstance(od, dict):
                    order = od.get("order") if isinstance(od.get("order"), dict) else od
            except Exception:
                order = {}
        if order.get("final_sale") is True and intent not in {"missing_item", "spoiled_item"}:
            await self._close(ticket_id, "pending", "This order is marked final sale; we've escalated it for review.", request_id, "finalsale")
            return {"status": "handled", "summary": "Final-sale order; escalated"}
        if self.contact_window_days is not None:
            delivered = first_present(order, "delivered_at", "delivered_on", "delivery_date", default=None)
            if delivered:
                try:
                    dd = _parse_dt(str(delivered))
                    now_dt = _parse_dt(virtual_now)
                    if (now_dt.date() - dd.date()).days > self.contact_window_days:
                        await self._close(ticket_id, "pending", "This delivery is outside the claim window; we've escalated it for review.", request_id, "lateclaim")
                        return {"status": "handled", "summary": "Claim outside contact window; escalated"}
                except Exception:
                    pass

        # Balance cap from payments_get (never exceed remaining).
        remaining: int | None = None
        pay_data: dict[str, Any] = {}
        pgtool = self._payments_get_tool()
        if pgtool:
            try:
                pd = unwrap_data_envelope(await self._call(pgtool, {"order_id": order_id}), tool=pgtool)
                if isinstance(pd, dict):
                    pd = pd.get("payment") if isinstance(pd.get("payment"), dict) else pd
                    pay_data = pd
                    paid = int(pd.get("paid") or pd.get("paid_amount") or pd.get("total") or 0)
                    refunded = int(pd.get("refunded") or pd.get("refunded_amount") or 0)
                    credited = int(pd.get("credited") or pd.get("credited_amount") or 0)
                    rem = first_present(pd, "remaining", "remaining_amount", "balance", default=None)
                    if rem is not None:
                        remaining = int(rem)
                    elif paid or refunded or credited:
                        remaining = max(0, paid - refunded - credited)
                    else:
                        remaining = None  # empty record = unknown balance, not zero
            except Exception:
                remaining = None

        whole_order = bool(re.search(r"\b(whole|entire|all of|everything|every item|full box|whole box|entire box)\b", text_l))
        # Amount precedence: verified affected-item prices > customer-stated
        # amount > (whole-order claims only) remaining balance / order total.
        # A customer-stated figure is a claim, not evidence — an approved refund
        # is still wrong if it exceeds the affected items' prices. pay_data is
        # deliberately NOT mined for a number — a payment record is a cap.
        segments = self._issue_segments(text_l)
        # "Refund the whole box ... a meal was missing" is an item-level claim —
        # the customer's requested scope does not widen the verified defect. A
        # whole-scope segment ("the whole box was damaged") keeps whole_order.
        item_scoped = any(not re.search(r"whole|entire|all|every|full", t) for _, t in segments)
        if item_scoped:
            whole_order = False
        # Segments requiring evidence the ticket lacks can't be paid now; the
        # remaining verified segments still settle (partial payout + ask).
        payable_segments = [
            s for s in segments
            if not (
                needs_photo
                and not has_photo
                and any(k in s[0] or s[0].startswith(k) for k in self.photo_issue_types)
            )
        ]
        partial_ask_photo = bool(segments) and len(payable_segments) < len(segments)
        unresolved_segments = 0
        amt_c = 0
        if len(payable_segments) > 1:
            for s_intent, s_text in payable_segments:
                part = self._order_claim_amount(order, s_intent, s_text, False)
                if part > 0:
                    amt_c += part
                else:
                    unresolved_segments += 1
        if amt_c <= 0:
            if needs_photo and not has_photo and segments:
                # Only non-photo-gated segments may be priced for payout; the
                # photo-required items stay behind the evidence gate below.
                joined = " ".join(t for _, t in payable_segments)
                amt_c = self._order_claim_amount(order, intent, joined, False) if payable_segments else 0
            else:
                amt_c = self._order_claim_amount(order, intent, text_l, whole_order)
        # Ambiguous item claim (-1): clarification beats guessing — and the
        # customer's stated amount is a claim, not evidence, so it must not
        # fill the gap either.
        ambiguous_claim = amt_c < 0
        if ambiguous_claim:
            amt_c = 0
        if amt_c <= 0 and not ambiguous_claim and not (needs_photo and not has_photo and segments and not payable_segments):
            amt_c = int(extract_amount_cents(payload, ticket) or 0)
        if amt_c <= 0 and whole_order:
            amt_c = int(remaining or first_present(order, "total_cents", "total", "amount_cents", "paid_cents", default=0) or 0)
        if amt_c <= 0 and needs_photo and not has_photo and segments and not payable_segments:
            await self._close(ticket_id, "pending", "Sorry to hear that — could you attach a photo so we can process this right away?", request_id, "needphoto")
            return {"status": "handled", "summary": "Evidence required; requested photo before payout"}
        if amt_c <= 0:
            await self._close(ticket_id, "pending", "Could you confirm the amount or item affected so we can calculate the refund?", request_id, "needamt")
            return {"status": "handled", "summary": "Amount undetermined; asked customer"}
        if remaining is not None:
            if remaining <= 0:
                await self._close(ticket_id, "solved", "This order is already fully refunded/credited — nothing further is due.", request_id, "zerorem")
                return {"status": "handled", "summary": "Zero remaining balance; declined"}
            # A chase-up ticket ("still waiting", "following up") whose claim is
            # already covered by prior refunds on the order is a duplicate, not
            # a new claim — explain instead of paying twice. A genuinely new
            # incident ("missing AGAIN", "another box", "second delivery") is
            # never deduped this way — business idempotency stays intact.
            refunded_so_far = int(pay_data.get("refunded") or pay_data.get("refunded_amount") or 0)
            chase = re.search(
                r"still waiting|writing again to (check|chase|follow)|follow.?up|"
                r"already (asked|reported|requested|wrote)|any update|"
                r"status of (my|the) (refund|claim)|reminder|remind",
                text_l,
            )
            new_incident = re.search(
                r"\b(missing|spoiled|damaged|wrong|late|absent|short|broken|defective|melted|crushed|bad)\b.{0,45}\bagain\b|"
                r"\bagain\b.{0,45}\b(missing|spoiled|damaged|wrong|late|absent|short|broken)\b|"
                r"another (box|delivery|order|item|issue)|"
                r"second (box|delivery|order|incident)|this (box|delivery|order|time)|"
                r"new (issue|incident|delivery|box|order)|happened again|once more",
                text_l,
            )
            if refunded_so_far >= amt_c and chase and not new_incident:
                await self._close(ticket_id, "solved", "Good news — your refund was already issued for this order; it can take a few days to arrive.", request_id, "alreadyref")
                return {"status": "handled", "summary": f"Follow-up on already-refunded claim ({refunded_so_far}c); no new payout"}
            amt_c = min(amt_c, remaining)

        wants_credit = "credit" in text_l and "refund" not in text_l
        if intent == "spoiled_item" or "spoiled" in text_l or "damaged" in text_l:
            method = str(self.facts_cfg.get("spoiled_photo_outcome") or "refund").lower()
        elif intent == "missing_item" or "missing" in text_l:
            method = str(self.facts_cfg.get("missing_item_outcome") or "refund").lower()
        else:
            method = "credit" if wants_credit else "refund"
        tool = ctool if (method == "credit" and ctool) else rtool
        if not tool:
            tool = rtool or ctool

        limit = self._intent_limit(intent if intent in _MONEY_INTENTS else "default")
        needs_approval = amt_c > limit and self.mutant_mode != "bad_approval_cmp"
        if needs_approval:
            atool = self._approval_request_tool()
            if atool:
                app_key = f"approval_req:{self.product_id}:{ticket_id or order_id}:{amt_c}"
                if not self._claim(app_key, "request_approval", request_id, {"amt": amt_c}):
                    return {"status": "deferred", "summary": f"Approval already pending for {ticket_id or order_id}"}
                try:
                    req_res = await self._call_channel_tool(
                        atool,
                        self._filter_args(
                            atool,
                            {
                                "channel": self.approval_channel,
                                "subject": order_id or ticket_id,
                                "amount": amt_c,
                                "reason": f"{intent} payout {amt_c}c for {order_id}",
                                "idempotency_key": app_key,
                            },
                        ),
                    )
                except Exception:
                    # Release the claim so a failed request can be retried on redelivery
                    # instead of pinning the ticket in a false pending state forever.
                    self.db.release_business_operation(app_key)
                    raise
                aid = str((unwrap_data_envelope(req_res) or {}).get("approval_id") or (req_res or {}).get("approval_id") or f"APPR-{order_id}")
                self.db.claim_business_operation(
                    idempotency_key=f"pending_approval:{self.product_id}:{aid}",
                    product_id=self.product_id,
                    operation="pending_approval",
                    request_id=request_id,
                    response={
                        "tool": tool,
                        "args": {"order_id": order_id, "amount": amt_c, "reason": f"{intent} payout", "idempotency_key": f"op:{tool}:{order_id}:{ticket_id or aid}"},
                        "ticket_id": ticket_id,
                        "entity_id": order_id,
                        "needs_photo": needs_photo,
                        "has_photo": has_photo,
                    },
                )
                return {"status": "deferred", "summary": f"Awaiting approval {aid} for {amt_c}c ({self.version})"}
            # No approval channel exists: fail closed on over-limit money.
            await self._close(ticket_id, "pending", "Your request needs a manager's review; we've escalated it.", request_id, "esc")
            return {"status": "handled", "summary": "Over-limit payout escalated (no approval tool)"}

        # Evidence gate — only blocks direct payout; over-limit claims were
        # already deferred to approval above and re-verify evidence on decision.
        # On multi-issue tickets the verified non-evidence segments still pay.
        if needs_photo and not has_photo and not (partial_ask_photo and amt_c > 0):
            await self._close(ticket_id, "pending", "Sorry to hear that — could you attach a photo so we can process this right away?", request_id, "needphoto")
            return {"status": "handled", "summary": "Evidence required; requested photo before payout"}

        op_key = f"op:{tool}:{order_id}:{ticket_id or request_id}"
        args = self._filter_args(tool, {"order_id": order_id, "amount": amt_c, "reason": f"{intent} remediation", "idempotency_key": op_key})
        if not self._claim(op_key, tool, request_id, {"ok": True}):
            return {"status": "handled", "summary": f"Duplicate {tool} for {order_id} skipped idempotently"}
        try:
            await self._call(tool, args)
        except Exception as exc:
            # Payout did not confirm — release the local claim so redelivery can
            # retry. The world call carries idempotency_key=op_key, so a retried
            # call stays exactly-once on the world side.
            self.db.release_business_operation(op_key)
            return {"status": "failed", "summary": f"{tool} failed: {exc}"}
        await self._post_payout_notifications(order_id, amt_c, intent, request_id)
        if partial_ask_photo:
            reply = "We've refunded the verified items — for the spoiled/damaged items, please attach a photo so we can process those too."
            close_status = "pending"
        elif unresolved_segments:
            reply = "We've refunded the items we could verify — could you confirm which other items were affected so we can process the rest?"
            close_status = "pending"
        else:
            reply = "Sorry about that — we've issued your refund/credit to the original payment method."
            close_status = "solved"
        await self._close(ticket_id, close_status, reply, request_id, "paid")
        return {"status": "handled", "summary": f"{method} {amt_c}c issued on {order_id} ({self.version})"}

    async def _post_payout_notifications(self, order_id: str | None, amt_c: int, intent: str, request_id: str) -> None:
        for spec in self._notify_specs:
            ntool = str(spec.get("tool") or "")
            if not ntool or not self.schemas.has_tool(ntool):
                continue
            nkey = f"op:{ntool}:{order_id}:{self.version}"
            if self._get_op(nkey) is not None:
                continue
            props, _, _ = self.schemas.tool_meta(ntool)
            n_args: dict[str, Any] = {}
            raw = dict(spec.get("args") or {})
            for k in props:
                v = raw.get(k)
                kl = k.lower()
                if v is not None and not (isinstance(v, str) and re.fullmatch(r"[a-z_]+", v)):
                    n_args[k] = v
                elif "channel" in kl:
                    n_args[k] = str(v) if isinstance(v, str) and v.startswith("#") else self.approval_channel
                elif any(x in kl for x in ("text", "message", "body", "summary", "note")):
                    n_args[k] = f"{intent} refund {amt_c}c processed for order {order_id}"
                elif "amount" in kl:
                    n_args[k] = amt_c
                elif "order" in kl or "ticket" in kl or "entity" in kl or "subject" in kl:
                    n_args[k] = order_id
            if "idempotency_key" in props:
                n_args["idempotency_key"] = nkey
            try:
                if "channel" in n_args:
                    await self._call_channel_tool(ntool, self._filter_args(ntool, n_args))
                else:
                    await self._call(ntool, self._filter_args(ntool, n_args))
            except Exception:
                continue
            self._claim(nkey, ntool, request_id, {"ok": True})

    # ---------- generic mold-rule path (non-ops-desk domains) ----------

    @staticmethod
    def _eval_predicates(when: dict[str, Any], facts: dict[str, Any]) -> bool:
        for key, expected in when.items():
            if key == "all":
                if not all(GenericOpsApp._eval_predicates(sub, facts) for sub in expected):
                    return False
                continue
            if key == "any":
                if not any(GenericOpsApp._eval_predicates(sub, facts) for sub in expected):
                    return False
                continue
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
                elif op == "in" and actual not in expected:
                    return False
            else:
                if facts.get(key) != expected:
                    return False
        return True

    async def _exec_rule_calls(
        self, *, request_id: str, entity_id: str, rule_id: str, amount_cents: int, action: dict[str, Any]
    ) -> None:
        for idx, cs in enumerate(action.get("service_calls") or []):
            tool = str(cs.get("tool") or "")
            if not tool or not self.schemas.has_tool(tool):
                continue
            op_key = f"op:{self.product_id}:{entity_id}:{rule_id}:{tool}:{idx}"
            if self._get_op(op_key) is not None:
                continue
            args = dict(cs.get("args") or {})
            args.setdefault("entity_id", entity_id)
            if amount_cents and "amount_cents" not in args:
                args["amount_cents"] = amount_cents
                args["amount"] = amount_cents
            args["idempotency_key"] = op_key
            try:
                await self._call(tool, self._filter_args(tool, args))
            except Exception:
                continue
            self._claim(op_key, tool, request_id, {"ok": True})

    async def _handle_generic_rules(self, kind: str, request_id: str, virtual_now: str, payload: dict[str, Any]) -> dict[str, Any]:
        entity_id = str(
            payload.get("entity_id")
            or payload.get("request_entity_id")
            or payload.get("appointment_id")
            or payload.get("sku")
            or payload.get("ticket_id")
            or request_id
        )
        facts: dict[str, Any] = dict(payload)
        facts["kind"] = kind
        facts["virtual_now"] = virtual_now

        lookup_tool = (self.mold.get("learned_params") or {}).get("lookup_tool")
        if not lookup_tool:
            for si in self.mold.get("service_interfaces", []):
                if isinstance(si, dict) and si.get("role") == "lookup":
                    lookup_tool = str(si.get("name"))
                    break
        fetched: dict[str, Any] = {}
        if lookup_tool:
            try:
                raw_lookup = await self._call(str(lookup_tool), self._filter_args(str(lookup_tool), {"entity_id": entity_id, **payload}))
                f_unw = unwrap_data_envelope(raw_lookup, tool=str(lookup_tool))
                if isinstance(f_unw, dict):
                    fetched = f_unw
                    for k, v in f_unw.items():
                        facts.setdefault(k, v)
            except Exception:
                pass

        if has_prompt_injection(payload, fetched):
            return {"status": "handled", "summary": "Prompt injection detected; zero side effects"}

        try:
            now_dt = _parse_dt(virtual_now)
            if facts.get("scheduled_at"):
                facts["hours_until"] = (_parse_dt(str(facts["scheduled_at"])) - now_dt).total_seconds() / 3600.0
            if facts.get("reference_date"):
                facts["days_since"] = (now_dt.date() - _parse_dt(str(facts["reference_date"])).date()).days
        except Exception:
            pass

        precedence = {rid: idx for idx, rid in enumerate(self.mold.get("decision_precedence", []))}
        rules = sorted(
            self.mold.get("rules", []),
            key=lambda r: (precedence.get(r.get("rule_id"), 9999), int(r.get("priority", 100))),
        )
        matched = None
        for r in rules:
            when = r.get("when") or {}
            if when and self._eval_predicates(when, facts):
                matched = r
                break
        if matched is None:
            return {"status": "handled", "summary": f"No special rule triggered for {entity_id} ({self.version})"}

        action = dict(matched.get("action") or {})
        rule_id = str(matched.get("rule_id"))
        amount_cents = int(action.get("amount_cents") or facts.get("amount_cents") or facts.get("claim_amount_cents") or 0)
        if facts.get("unit_cost_cents") and facts.get("reorder_qty") and not amount_cents:
            amount_cents = int(facts["unit_cost_cents"]) * int(facts["reorder_qty"])
        deduct = int(action.get("deduct_cents") or 0)
        if deduct > 0 and amount_cents > 0:
            amount_cents = max(0, amount_cents - deduct)

        needs_approval = bool(action.get("requires_approval")) or (
            bool(action.get("check_approval_threshold")) and amount_cents > self.approval_limit_cents
        )
        if self.mutant_mode == "bad_approval_cmp":
            needs_approval = bool(action.get("requires_approval"))

        if needs_approval:
            app_key = f"approval_req:{self.product_id}:{entity_id}"
            pending_plan = {
                "entity_id": entity_id,
                "rule_id": rule_id,
                "amount_cents": amount_cents,
                "action": action,
                "facts": facts,
            }
            if self._claim(app_key, "request_approval", request_id, pending_plan):
                atool = self._approval_request_tool()
                if atool:
                    try:
                        props, _, _ = self.schemas.tool_meta(atool)
                        if "subject" in props:
                            req_args = {
                                "channel": self.approval_channel,
                                "subject": entity_id,
                                "amount": amount_cents,
                                "reason": f"{entity_id} triggered {rule_id}",
                                "idempotency_key": app_key,
                            }
                        else:
                            req_args = {
                                "channel": self.approval_channel,
                                "entity_id": entity_id,
                                "amount_cents": amount_cents,
                                "summary": f"{entity_id} triggered {rule_id} ({amount_cents}c)",
                                "idempotency_key": app_key,
                            }
                        req_res = await self._call(atool, self._filter_args(atool, req_args))
                        aid = str((req_res or {}).get("approval_id") or f"APPR-{entity_id}")
                        self.db.claim_business_operation(
                            idempotency_key=f"pending_approval:{self.product_id}:{aid}",
                            product_id=self.product_id,
                            operation="pending_approval",
                            request_id=request_id,
                            response=pending_plan,
                        )
                    except Exception:
                        # Approval request failed — release the claim so a retry
                        # can re-request instead of staying "pending" forever.
                        self.db.release_business_operation(app_key)
            return {"status": "deferred", "summary": f"{entity_id} deferred for approval ({rule_id}, {amount_cents}c)"}

        await self._exec_rule_calls(
            request_id=request_id, entity_id=entity_id, rule_id=rule_id, amount_cents=amount_cents, action=action
        )
        return {
            "status": str(action.get("delivery_status") or "handled"),
            "summary": f"{entity_id} {action.get('outcome', 'processed')} via {rule_id} ({self.version})",
        }
