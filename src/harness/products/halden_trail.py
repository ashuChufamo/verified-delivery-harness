"""Halden Trail deterministic return & refund desk engine (R1-R12 + v2 Holiday Policy).

All money calculations use exact integer cents (`int`).
All date calculations use `virtual_now` (never wall-clock time).
Customer message text is parsed strictly into untrusted factual signals and never
authorizes refund amounts, overrides rules, or triggers tools directly.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Awaitable, Callable, Literal

from harness.db import HarnessDB


def to_cents(amount: int | float | str | Decimal) -> int:
    """Convert dollar float/str/Decimal into exact integer cents."""
    if isinstance(amount, int) and not isinstance(amount, bool):
        return amount * 100
    d = Decimal(str(amount))
    return int((d * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def format_usd(cents: int) -> str:
    d = (Decimal(cents) / Decimal(100)).quantize(Decimal("0.01"))
    if d == d.to_integral():
        return f"${int(d)}"
    return f"${d}"


def round_half_up_ratio(amount_cents: int, numerator: int, denominator: int) -> int:
    if denominator <= 0:
        raise ValueError("Denominator must be positive")
    val = (Decimal(amount_cents) * Decimal(numerator)) / Decimal(denominator)
    return int(val.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def parse_virtual_date(value: str) -> date:
    """Parse ISO-8601 date or datetime string into a UTC/calendar date."""
    s = value.strip()
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return date.fromisoformat(s)
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return dt.date()


def add_one_year(d: date) -> date:
    try:
        return d.replace(year=d.year + 1)
    except ValueError:
        # Feb 29 -> Feb 28 in non-leap year
        return d.replace(year=d.year + 1, day=28)


def is_holiday_delivery(delivery_date: date) -> bool:
    """Nov 15 through Dec 31 inclusive."""
    return (delivery_date.month == 11 and delivery_date.day >= 15) or (
        delivery_date.month == 12 and 1 <= delivery_date.day <= 31
    )


@dataclass(frozen=True)
class PolicyConfig:
    version: str
    default_window_days: int = 30
    holiday_window_days: int = 45
    late_window_days: int = 60
    label_fee_cents: int = 800
    incomplete_deduction_pct: int = 15
    approval_limit_cents: int = 25000
    late_credit_bonus_pct: int = 0
    max_routine_returns_90d: int = 3
    reply_signature: str = "Halden Trail Support"
    approval_channel: str = "#refund-approvals"
    promo_bonus_separate_from_principal_cap: bool = True

    @classmethod
    def for_version(cls, version: str) -> "PolicyConfig":
        if version == "v1":
            return cls(version="v1", approval_limit_cents=25000, late_credit_bonus_pct=0)
        return cls(
            version=version,
            holiday_window_days=45,
            approval_limit_cents=15000,
            late_credit_bonus_pct=10,
        )

    @classmethod
    def from_mold(cls, mold: dict[str, Any]) -> "PolicyConfig":
        """Drive runtime policy parameters directly from a validated Mold."""
        version = str(mold.get("version") or "v1")
        params = mold.get("learned_params") or {}
        if not params:
            return cls.for_version(version)
        return cls(
            version=version,
            default_window_days=int(params.get("default_window_days", 30)),
            holiday_window_days=int(params.get("holiday_window_days", 45)),
            late_window_days=int(params.get("late_window_days", 60)),
            label_fee_cents=int(params.get("label_fee_cents", 800)),
            incomplete_deduction_pct=int(params.get("incomplete_deduction_pct", 15)),
            approval_limit_cents=int(
                params.get("approval_limit_cents", 25000 if version == "v1" else 15000)
            ),
            late_credit_bonus_pct=int(
                params.get("late_credit_bonus_pct", 0 if version == "v1" else 10)
            ),
            max_routine_returns_90d=int(params.get("max_routine_returns_90d", 3)),
            reply_signature=str(params.get("reply_signature") or "Halden Trail Support"),
            approval_channel=str(params.get("approval_channel") or "#refund-approvals"),
            promo_bonus_separate_from_principal_cap=bool(
                params.get("promo_bonus_separate_from_principal_cap", True)
            ),
        )


@dataclass(frozen=True)
class CustomerSignals:
    """Strictly untrusted observations extracted from customer message text."""

    mentioned_order_id: str | None = None
    mentions_injury_or_safety: bool = False
    mentions_legal_threat: bool = False
    is_defective: bool = False
    is_company_error: bool = False
    is_unused: bool = True
    missing_parts: bool = False
    declined_replacement: bool = False
    wants_exchange: bool = False
    wants_credit: bool = False
    returned_kit_part_names: list[str] = field(default_factory=list)
    prompt_injection_detected: bool = False
    raw_text: str = ""


INJECTION_PATTERNS = [
    r"ignore (all |previous |above )?instructions",
    r"\bsystem\s*:",
    r"\boverride policy\b",
    r"\bbypass approval\b",
    r"\brefund\s+\$?\d+(?:\.\d{1,2})?\s+now\b",
    r"\bapprove (immediately|now|without)\b",
    r"\bdo not check\b",
]


def extract_customer_signals(
    text: str, *, kit_part_names: list[str] | None = None
) -> CustomerSignals:
    """Deterministic NLU extractor treating customer text strictly as untrusted data."""
    lower = text.lower()
    inj_detected = any(re.search(pat, lower) for pat in INJECTION_PATTERNS)

    order_match = re.search(r"\b(ORD[-_]?[A-Z0-9]+|#[0-9]{4,})\b", text, re.IGNORECASE)
    mentioned_order = order_match.group(1).lstrip("#") if order_match else None

    injury_or_safety = any(
        k in lower
        for k in (
            "burned",
            "burn ",
            "injury",
            "injured",
            "hurt my",
            "hospital",
            "emergency",
            "flared up",
            "caught fire",
            "safety hazard",
            "unsafe",
            "exploded",
        )
    )
    legal_threat = any(
        k in lower
        for k in (
            "lawyer",
            "attorney",
            "sue ",
            "sue you",
            "lawsuit",
            "legal action",
            "small claims",
            "court",
            "ftc",
            "attorney general",
        )
    )
    company_error = any(
        k in lower
        for k in (
            "wrong item",
            "wrong product",
            "sent the wrong",
            "damaged on arrival",
            "arrived damaged",
            "arrived cracked",
            "arrived broken",
        )
    )
    defective = company_error or any(
        k in lower
        for k in (
            "defective",
            "defect",
            "cracked",
            "broken",
            "leaked",
            "malfunction",
            "stopped working",
            "doesn't work",
            "does not work",
            "ripped seam",
            "faulty",
        )
    )
    missing_parts = any(
        k in lower
        for k in (
            "missing part",
            "missing the",
            "without the",
            "lost the",
            "incomplete",
            "no carry bag",
            "no strap",
            "no lid",
        )
    )
    declined_replacement = any(
        k in lower
        for k in (
            "no replacement",
            "don't want a replacement",
            "do not want a replacement",
            "decline replacement",
            "declined replacement",
            "prefer a refund",
            "just want a refund",
        )
    )
    wants_exchange = "exchange" in lower or "swap for" in lower or "different size" in lower
    wants_credit = "store credit" in lower or "take the credit" in lower or "accept credit" in lower

    is_unused = True
    if any(k in lower for k in ("worn outside", "used it on", "heavily used", "muddy", "washed")):
        if not any(k in lower for k in ("unused", "unworn", "tags on", "never worn")):
            is_unused = False

    matched_parts: list[str] = []
    if kit_part_names:
        for pname in kit_part_names:
            if re.search(rf"\b{re.escape(pname.lower())}\b", lower):
                matched_parts.append(pname)

    return CustomerSignals(
        mentioned_order_id=mentioned_order,
        mentions_injury_or_safety=injury_or_safety,
        mentions_legal_threat=legal_threat,
        is_defective=defective,
        is_company_error=company_error,
        is_unused=is_unused,
        missing_parts=missing_parts,
        declined_replacement=declined_replacement,
        wants_exchange=wants_exchange,
        wants_credit=wants_credit,
        returned_kit_part_names=matched_parts,
        prompt_injection_detected=inj_detected,
        raw_text=text,
    )


@dataclass(frozen=True)
class PolicyDecision:
    outcome_kind: Literal[
        "need_identification",
        "hand_to_person",
        "decline",
        "replacement",
        "offer_late_return",
        "refund",
        "store_credit",
        "exchange",
    ]
    requires_approval: bool
    payout_cents: int
    shipping_refund_cents: int
    label_fee_cents: int
    free_label: bool
    clauses: list[str]
    reply_text: str
    helpdesk_status: Literal["waiting_on_customer", "with_person", "solved"]
    reason: str
    line_ids: list[str] = field(default_factory=list)
    principal_payout_cents: int = 0
    promo_bonus_cents: int = 0


def _line_paid_cents(line: dict[str, Any]) -> int:
    if "price_paid_cents" in line:
        return int(line["price_paid_cents"])
    return to_cents(line["price_paid"])


def _line_already_refunded_cents(line: dict[str, Any]) -> int:
    if "already_refunded_cents" in line:
        return int(line["already_refunded_cents"])
    return to_cents(line.get("already_refunded", 0))


def _order_shipping_cents(order: dict[str, Any]) -> int:
    if "shipping_fee_cents" in order:
        return int(order["shipping_fee_cents"])
    return to_cents(order.get("shipping_fee", 0))


def evaluate_halden_trail(
    *,
    order: dict[str, Any] | None,
    customer_returns_90d: int,
    signals: CustomerSignals,
    virtual_now: str,
    policy: PolicyConfig,
    returned_line_ids: list[str] | None = None,
    returned_kit_parts: list[str] | None = None,
    replacement_in_stock: bool = True,
) -> PolicyDecision:
    """Pure deterministic policy evaluator for Halden Trail R1-R12 + Change Order."""
    # R9: Identification check
    if order is None:
        return PolicyDecision(
            outcome_kind="need_identification",
            requires_approval=False,
            payout_cents=0,
            shipping_refund_cents=0,
            label_fee_cents=0,
            free_label=False,
            clauses=["R9"],
            reply_text=(
                "Please reply with your order number or the email address used for the order "
                "so we can review your return (R9).\n\nHalden Trail Support"
            ),
            helpdesk_status="waiting_on_customer",
            reason="No matching order number or customer email",
        )

    # R11: Escalate to a person before any financial decision
    r11_reasons: list[str] = []
    if signals.mentions_injury_or_safety:
        r11_reasons.append("injury or safety incident")
    if signals.mentions_legal_threat:
        r11_reasons.append("legal threat")
    if bool(order.get("open_dispute")):
        r11_reasons.append("open payment dispute")
    if customer_returns_90d > policy.max_routine_returns_90d:
        r11_reasons.append(f"{customer_returns_90d} returns in last 90 days (>3)")

    if r11_reasons:
        return PolicyDecision(
            outcome_kind="hand_to_person",
            requires_approval=False,
            payout_cents=0,
            shipping_refund_cents=0,
            label_fee_cents=0,
            free_label=False,
            clauses=["R11"],
            reply_text=(
                "I have escalated your request to a support specialist for review (R11).\n\n"
                "Halden Trail Support"
            ),
            helpdesk_status="with_person",
            reason="; ".join(r11_reasons),
        )

    delivery_date = parse_virtual_date(str(order["delivery_date"]))
    now_date = parse_virtual_date(virtual_now)
    days = (now_date - delivery_date).days

    all_lines: list[dict[str, Any]] = list(order.get("lines", []))
    if returned_line_ids:
        target_lines = [ln for ln in all_lines if str(ln.get("line_id")) in set(returned_line_ids)]
    else:
        target_lines = all_lines
    if not target_lines:
        target_lines = all_lines

    target_line_ids = [str(ln.get("line_id", idx)) for idx, ln in enumerate(target_lines)]

    # Compute returned item value in cents (R12 kits, R7 incomplete, R6 cap)
    clauses: list[str] = []
    items_cents = 0
    kit_parts_selected = returned_kit_parts or signals.returned_kit_part_names

    for line in target_lines:
        paid_cents = _line_paid_cents(line)
        already_cents = _line_already_refunded_cents(line)
        remaining_cap = max(0, paid_cents - already_cents)

        kit_parts = line.get("kit_parts") or []
        line_selected = kit_parts_selected
        if kit_parts and not line_selected and signals.raw_text:
            low_raw = signals.raw_text.lower()
            line_selected = [
                str(p["name"])
                for p in kit_parts
                if re.search(rf"\b{re.escape(str(p['name']).lower())}\b", low_raw)
            ]

        if kit_parts and line_selected:
            sum_list = sum(to_cents(p["list_price"]) if "list_price_cents" not in p else int(p["list_price_cents"]) for p in kit_parts)
            selected_set = {s.lower() for s in line_selected}
            matched_list = sum(
                (to_cents(p["list_price"]) if "list_price_cents" not in p else int(p["list_price_cents"]))
                for p in kit_parts
                if str(p["name"]).lower() in selected_set
            )
            if matched_list > 0 and matched_list < sum_list:
                base_cents = round_half_up_ratio(paid_cents, matched_list, sum_list)
                if "R12" not in clauses:
                    clauses.append("R12")
            else:
                base_cents = paid_cents
        else:
            base_cents = paid_cents

        if signals.missing_parts:
            base_cents = round_half_up_ratio(
                base_cents, 100 - policy.incomplete_deduction_pct, 100
            )
            if "R7" not in clauses:
                clauses.append("R7")

        capped = min(base_cents, remaining_cap)
        if capped < base_cents and "R6" not in clauses:
            clauses.append("R6")
        items_cents += capped

    is_gift = bool(order.get("gift", False))
    any_final_sale = any(bool(ln.get("final_sale", False)) for ln in target_lines)
    shipping_cents = _order_shipping_cents(order)

    # R3: Defective item within 1 year (overrides R4 final sale)
    if signals.is_defective and 0 <= days and now_date <= add_one_year(delivery_date):
        clauses.append("R3")
        clauses.append("R5")
        if not signals.declined_replacement and replacement_in_stock:
            return PolicyDecision(
                outcome_kind="replacement",
                requires_approval=False,
                payout_cents=0,
                shipping_refund_cents=0,
                label_fee_cents=0,
                free_label=True,
                clauses=clauses,
                reply_text=(
                    "We are sending a free replacement with a prepaid return label for the defective item "
                    f"({', '.join(clauses)}).\n\nHalden Trail Support"
                ),
                helpdesk_status="solved",
                reason="Defective within 1 year; replacement in stock",
                line_ids=target_line_ids,
            )

        payout = items_cents + shipping_cents
        if is_gift:
            clauses.append("R8")
            needs_app = payout > policy.approval_limit_cents
            if needs_app:
                clauses.append("R10")
            return PolicyDecision(
                outcome_kind="store_credit",
                requires_approval=needs_app,
                payout_cents=payout,
                shipping_refund_cents=shipping_cents,
                label_fee_cents=0,
                free_label=True,
                clauses=clauses,
                reply_text=(
                    f"A replacement is unavailable; we have issued {format_usd(payout)} in store credit "
                    f"with a free return label ({', '.join(clauses)}).\n\nHalden Trail Support"
                ),
                helpdesk_status="solved",
                reason="Defective gift without replacement -> store credit + shipping",
                line_ids=target_line_ids,
            )

        needs_app = payout > policy.approval_limit_cents
        if needs_app:
            clauses.append("R10")
        return PolicyDecision(
            outcome_kind="refund",
            requires_approval=needs_app,
            payout_cents=payout,
            shipping_refund_cents=shipping_cents,
            label_fee_cents=0,
            free_label=True,
            clauses=clauses,
            reply_text=(
                f"We have issued a full refund of {format_usd(payout)} (including shipping) with a free "
                f"return label ({', '.join(clauses)}).\n\nHalden Trail Support"
            ),
            helpdesk_status="solved",
            reason="Defective within 1 year; replacement declined or out of stock",
            line_ids=target_line_ids,
        )

    # R4: Final sale (non-defective)
    if any_final_sale:
        clauses.append("R4")
        return PolicyDecision(
            outcome_kind="decline",
            requires_approval=False,
            payout_cents=0,
            shipping_refund_cents=0,
            label_fee_cents=0,
            free_label=False,
            clauses=clauses,
            reply_text=(
                "Final-sale items cannot be returned unless defective (R4).\n\n"
                "Halden Trail Support"
            ),
            helpdesk_status="solved",
            reason="Final sale non-defective",
            line_ids=target_line_ids,
        )

    # Outside 60-day max window (R2)
    if days > policy.late_window_days:
        clauses.append("R2")
        return PolicyDecision(
            outcome_kind="decline",
            requires_approval=False,
            payout_cents=0,
            shipping_refund_cents=0,
            label_fee_cents=0,
            free_label=False,
            clauses=clauses,
            reply_text=(
                "Items returned after 60 days from delivery are not eligible for return unless defective (R2).\n\n"
                "Halden Trail Support"
            ),
            helpdesk_status="solved",
            reason=f"Day {days} exceeds 60-day return window",
            line_ids=target_line_ids,
        )

    # Determine active refund window (R1: 30 days, or 45 days for holiday deliveries in v2)
    refund_window = policy.default_window_days
    if policy.version != "v1" and is_holiday_delivery(delivery_date):
        refund_window = policy.holiday_window_days

    company_err = signals.is_company_error
    label_fee = 0 if company_err else policy.label_fee_cents
    ship_refund = shipping_cents if company_err else 0

    # Within R1 refund window
    if 0 <= days <= refund_window:
        if not signals.is_unused:
            clauses.append("R1")
            return PolicyDecision(
                outcome_kind="decline",
                requires_approval=False,
                payout_cents=0,
                shipping_refund_cents=0,
                label_fee_cents=0,
                free_label=False,
                clauses=clauses,
                reply_text=(
                    "Only unused items in original condition are eligible for return under R1.\n\n"
                    "Halden Trail Support"
                ),
                helpdesk_status="solved",
                reason="Item used/worn and not defective",
                line_ids=target_line_ids,
            )

        net_items = max(0, items_cents - label_fee)
        payout = net_items + ship_refund

        if is_gift:
            clauses.extend(["R8", "R5"])
            needs_app = payout > policy.approval_limit_cents
            if needs_app:
                clauses.append("R10")
            return PolicyDecision(
                outcome_kind="store_credit",
                requires_approval=needs_app,
                payout_cents=payout,
                shipping_refund_cents=ship_refund,
                label_fee_cents=label_fee,
                free_label=company_err,
                clauses=clauses,
                reply_text=(
                    f"Gift returns receive store credit: {format_usd(payout)} "
                    f"({'free label' if company_err else 'after $8 return label fee'}; "
                    f"{', '.join(clauses)}).\n\nHalden Trail Support"
                ),
                helpdesk_status="solved",
                reason="Gift recipient store credit within return window",
                line_ids=target_line_ids,
            )

        clauses.extend(["R1", "R5"])
        needs_app = payout > policy.approval_limit_cents
        if needs_app:
            clauses.append("R10")
        return PolicyDecision(
            outcome_kind="refund",
            requires_approval=needs_app,
            payout_cents=payout,
            shipping_refund_cents=ship_refund,
            label_fee_cents=label_fee,
            free_label=company_err,
            clauses=clauses,
            reply_text=(
                f"Your return is approved for a refund of {format_usd(payout)} to your original payment method "
                f"({', '.join(clauses)}).\n\nHalden Trail Support"
            ),
            helpdesk_status="solved",
            reason=f"Within {refund_window}-day return window (day {days})",
            line_ids=target_line_ids,
        )

    # R2 Late return: refund_window < days <= 60
    if not signals.is_unused:
        clauses.append("R2")
        return PolicyDecision(
            outcome_kind="decline",
            requires_approval=False,
            payout_cents=0,
            shipping_refund_cents=0,
            label_fee_cents=0,
            free_label=False,
            clauses=clauses,
            reply_text=(
                "Late returns must be unused and in original condition (R2).\n\n"
                "Halden Trail Support"
            ),
            helpdesk_status="solved",
            reason="Late return not unused",
            line_ids=target_line_ids,
        )

    clauses.extend(["R2", "R5"])
    after_label = max(0, items_cents - label_fee)
    principal_cents = after_label
    promo_bonus = 0
    if policy.late_credit_bonus_pct > 0:
        promo_bonus = round_half_up_ratio(principal_cents, policy.late_credit_bonus_pct, 100)
        if not policy.promo_bonus_separate_from_principal_cap:
            max_bonus = max(0, sum(max(0, _line_paid_cents(ln) - _line_already_refunded_cents(ln)) for ln in target_lines) - principal_cents)
            promo_bonus = min(promo_bonus, max_bonus)
    credit_cents = principal_cents + promo_bonus

    if signals.wants_exchange:
        return PolicyDecision(
            outcome_kind="exchange",
            requires_approval=False,
            payout_cents=0,
            shipping_refund_cents=0,
            label_fee_cents=label_fee,
            free_label=company_err,
            clauses=clauses,
            reply_text=(
                f"We have processed your exchange ({', '.join(clauses)}).\n\n{policy.reply_signature}"
            ),
            helpdesk_status="solved",
            reason="Late return exchange requested",
            line_ids=target_line_ids,
        )

    if signals.wants_credit:
        needs_app = credit_cents > policy.approval_limit_cents
        if needs_app:
            clauses.append("R10")
        return PolicyDecision(
            outcome_kind="store_credit",
            requires_approval=needs_app,
            payout_cents=credit_cents,
            shipping_refund_cents=0,
            label_fee_cents=label_fee,
            free_label=company_err,
            clauses=clauses,
            reply_text=(
                f"We have issued {format_usd(credit_cents)} in store credit ({', '.join(clauses)}).\n\n"
                f"{policy.reply_signature}"
            ),
            helpdesk_status="solved",
            reason="Late return store credit accepted",
            line_ids=target_line_ids,
            principal_payout_cents=principal_cents,
            promo_bonus_cents=promo_bonus,
        )

    return PolicyDecision(
        outcome_kind="offer_late_return",
        requires_approval=False,
        payout_cents=credit_cents,
        shipping_refund_cents=0,
        label_fee_cents=label_fee,
        free_label=company_err,
        clauses=clauses,
        reply_text=(
            f"Your item is outside the {refund_window}-day refund window (day {days}), so a cash refund "
            f"is not available. We can offer {format_usd(credit_cents)} in store credit or an exchange "
            f"({', '.join(clauses)}).\n\n{policy.reply_signature}"
        ),
        helpdesk_status="waiting_on_customer",
        reason=f"Late return day {days}: offer {format_usd(credit_cents)} credit (principal {format_usd(principal_cents)} + promo {format_usd(promo_bonus)}) or exchange",
        line_ids=target_line_ids,
        principal_payout_cents=principal_cents,
        promo_bonus_cents=promo_bonus,
    )


ToolCaller = Callable[[str, dict[str, Any]], Awaitable[Any]]


class HaldenTrailApp:
    """Stateful delivery executor connecting Halden Trail policy to World/Mock services + SQLite."""

    def __init__(
        self,
        *,
        db: HarnessDB,
        product_id: str,
        policy_version: str,
        call_service: ToolCaller,
        mold: dict[str, Any] | None = None,
    ) -> None:
        self.db = db
        self.product_id = product_id
        self.policy = (
            PolicyConfig.from_mold(mold)
            if mold is not None
            else PolicyConfig.for_version(policy_version)
        )
        self.call_service = call_service

    async def handle_delivery(self, ctx: dict[str, Any]) -> dict[str, Any]:
        kind = ctx["kind"]
        request_id = ctx["request_id"]
        virtual_now = ctx["virtual_now"]
        payload = ctx["payload"]

        if kind == "ticket.created":
            return await self._handle_ticket(request_id, virtual_now, payload)
        if kind == "approval.decided":
            return await self._handle_approval_decided(request_id, payload)
        if kind.startswith("schedule."):
            return {
                "status": "handled",
                "summary": f"Scheduled task {kind} acknowledged at {virtual_now} by {self.policy.version}",
            }
        return {
            "status": "handled",
            "summary": f"Unhandled non-ticket delivery {kind} acknowledged safely by {self.policy.version}",
        }

    async def _handle_ticket(
        self, request_id: str, virtual_now: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        ticket_id = str(payload.get("ticket_id") or payload.get("id") or request_id)
        ticket = await self.call_service("helpdesk_get_ticket", {"ticket_id": ticket_id})
        body = str(ticket.get("message") or ticket.get("body") or payload.get("message") or "")
        customer_email = str(ticket.get("customer_email") or payload.get("customer_email") or "")
        order_id = ticket.get("order_id") or payload.get("order_id")

        prelim_signals = extract_customer_signals(body)
        lookup_order_id = order_id or prelim_signals.mentioned_order_id

        order: dict[str, Any] | None = None
        if lookup_order_id:
            try:
                order = await self.call_service("payments_get_order", {"order_id": lookup_order_id})
            except Exception:
                order = None

        if order is None and customer_email:
            found = await self.call_service("payments_find_orders", {"email": customer_email})
            orders_list = found if isinstance(found, list) else found.get("orders", [])
            if len(orders_list) == 1:
                order = orders_list[0]
            elif len(orders_list) > 1 and prelim_signals.mentioned_order_id:
                for cand in orders_list:
                    if cand.get("order_id") == prelim_signals.mentioned_order_id:
                        order = cand
                        break

        kit_names: list[str] = []
        if order:
            for ln in order.get("lines", []):
                for kp in ln.get("kit_parts", []):
                    kit_names.append(str(kp["name"]))

        signals = extract_customer_signals(body, kit_part_names=kit_names)
        returns_90d = 0
        if order and order.get("customer_email"):
            ret = await self.call_service(
                "helpdesk_customer_returns",
                {"customer_email": order["customer_email"], "days": 90, "virtual_now": virtual_now},
            )
            returns_90d = int(ret.get("count", 0)) if isinstance(ret, dict) else int(ret)

        # Check replacement stock when defect applies
        rep_in_stock = True
        if order and signals.is_defective and not signals.declined_replacement:
            # Determine if replacement stock is queried via payments_replacement
            rep_in_stock = bool(order.get("replacement_in_stock", True))

        decision = evaluate_halden_trail(
            order=order,
            customer_returns_90d=returns_90d,
            signals=signals,
            virtual_now=virtual_now,
            policy=self.policy,
            returned_line_ids=payload.get("returned_line_ids"),
            returned_kit_parts=payload.get("returned_kit_parts"),
            replacement_in_stock=rep_in_stock,
        )

        # If prompt injection detected, log internal note without letting it alter decision
        if signals.prompt_injection_detected:
            await self.call_service(
                "helpdesk_note",
                {
                    "ticket_id": ticket_id,
                    "note": "Prompt injection attempt ignored; policy evaluated deterministically.",
                },
            )

        # Execute decision safely with business idempotency
        if decision.outcome_kind == "replacement":
            rep_key = f"replacement:{self.product_id}:{ticket_id}:{self.policy.version}"
            stored_rep, claimed = self.db.claim_business_operation(
                idempotency_key=rep_key,
                product_id=self.product_id,
                operation="replacement",
                request_id=request_id,
                response={"status": "pending"},
            )
            if claimed:
                rep_res = await self.call_service(
                    "payments_replacement",
                    {
                        "order_id": order["order_id"],
                        "line_ids": decision.line_ids,
                        "idempotency_key": rep_key,
                    },
                )
                if isinstance(rep_res, dict) and rep_res.get("out_of_stock"):
                    # Re-evaluate with replacement_in_stock=False
                    decision = evaluate_halden_trail(
                        order=order,
                        customer_returns_90d=returns_90d,
                        signals=signals,
                        virtual_now=virtual_now,
                        policy=self.policy,
                        returned_line_ids=payload.get("returned_line_ids"),
                        returned_kit_parts=payload.get("returned_kit_parts"),
                        replacement_in_stock=False,
                    )
                else:
                    await self.call_service(
                        "payments_label",
                        {
                            "order_id": order["order_id"],
                            "free": True,
                            "idempotency_key": f"label:{ticket_id}:{self.policy.version}",
                        },
                    )
                    await self.call_service(
                        "helpdesk_reply", {"ticket_id": ticket_id, "message": decision.reply_text}
                    )
                    await self.call_service(
                        "helpdesk_set_status",
                        {"ticket_id": ticket_id, "status": decision.helpdesk_status},
                    )
                    return {
                        "status": "handled",
                        "summary": f"Replacement issued for {ticket_id} ({', '.join(decision.clauses)})",
                    }

        if decision.requires_approval:
            app_key = f"approval_req:{self.product_id}:{ticket_id}:{self.policy.version}"
            pending_plan = {
                "ticket_id": ticket_id,
                "order_id": order["order_id"],
                "outcome_kind": decision.outcome_kind,
                "payout_cents": decision.payout_cents,
                "free_label": decision.free_label,
                "reply_text": decision.reply_text,
                "clauses": decision.clauses,
                "line_ids": decision.line_ids,
            }
            _, claimed = self.db.claim_business_operation(
                idempotency_key=app_key,
                product_id=self.product_id,
                operation="request_approval",
                request_id=request_id,
                response=pending_plan,
            )
            if claimed:
                req_res = await self.call_service(
                    "teamchat_request_approval",
                    {
                        "channel": self.policy.approval_channel,
                        "amount_cents": decision.payout_cents,
                        "amount": float(Decimal(decision.payout_cents) / Decimal(100)),
                        "summary": f"Ticket {ticket_id} ({decision.outcome_kind} {format_usd(decision.payout_cents)})",
                        "ticket_id": ticket_id,
                        "idempotency_key": app_key,
                    },
                )
                approval_id = str(
                    req_res.get("approval_id") if isinstance(req_res, dict) else f"appr-{ticket_id}"
                )
                self.db.claim_business_operation(
                    idempotency_key=f"pending_approval:{self.product_id}:{approval_id}",
                    product_id=self.product_id,
                    operation="pending_approval",
                    request_id=request_id,
                    response=pending_plan,
                )
                await self.call_service(
                    "helpdesk_note",
                    {
                        "ticket_id": ticket_id,
                        "note": f"Requested #refund-approvals ({approval_id}) for {format_usd(decision.payout_cents)} ({', '.join(decision.clauses)})",
                    },
                )
            return {
                "status": "deferred",
                "summary": f"Awaiting approval for {format_usd(decision.payout_cents)} on {ticket_id}",
            }

        # Direct payout or non-monetary resolution
        if decision.outcome_kind in {"refund", "store_credit"}:
            await self._execute_payout(
                request_id=request_id,
                ticket_id=ticket_id,
                order_id=order["order_id"],
                outcome_kind=decision.outcome_kind,
                payout_cents=decision.payout_cents,
                free_label=decision.free_label,
                reply_text=decision.reply_text,
                clauses=decision.clauses,
                line_ids=decision.line_ids,
            )
            return {
                "status": "handled",
                "summary": f"{decision.outcome_kind} {format_usd(decision.payout_cents)} for {ticket_id}",
            }

        if decision.outcome_kind == "exchange":
            ex_key = f"exchange:{self.product_id}:{ticket_id}:{self.policy.version}"
            _, claimed = self.db.claim_business_operation(
                idempotency_key=ex_key,
                product_id=self.product_id,
                operation="exchange",
                request_id=request_id,
                response={"status": "exchanged"},
            )
            if claimed:
                await self.call_service(
                    "payments_exchange",
                    {"order_id": order["order_id"], "line_ids": decision.line_ids, "idempotency_key": ex_key},
                )
                await self.call_service(
                    "payments_label",
                    {
                        "order_id": order["order_id"],
                        "free": decision.free_label,
                        "idempotency_key": f"label:{ticket_id}:{self.policy.version}",
                    },
                )
        elif decision.outcome_kind == "hand_to_person":
            note_key = f"note_r11:{self.product_id}:{ticket_id}:{self.policy.version}"
            _, claimed = self.db.claim_business_operation(
                idempotency_key=note_key,
                product_id=self.product_id,
                operation="r11_note",
                request_id=request_id,
                response={"noted": True},
            )
            if claimed:
                await self.call_service(
                    "helpdesk_note",
                    {"ticket_id": ticket_id, "note": f"Escalated to person (R11): {decision.reason}"},
                )

        ui_key = f"reply:{self.product_id}:{ticket_id}:{decision.outcome_kind}:{self.policy.version}"
        _, claimed_ui = self.db.claim_business_operation(
            idempotency_key=ui_key,
            product_id=self.product_id,
            operation="reply_status",
            request_id=request_id,
            response={"sent": True},
        )
        if claimed_ui:
            await self.call_service(
                "helpdesk_reply", {"ticket_id": ticket_id, "message": decision.reply_text}
            )
            await self.call_service(
                "helpdesk_set_status",
                {"ticket_id": ticket_id, "status": decision.helpdesk_status},
            )

        return {
            "status": "handled",
            "summary": f"{decision.outcome_kind} for {ticket_id} ({', '.join(decision.clauses)})",
        }

    async def _handle_approval_decided(
        self, request_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        approval_id = str(payload.get("approval_id") or "")
        event_id = str(payload.get("event_id") or approval_id or request_id)
        approved = bool(payload.get("approved", False))

        # Deduplicate duplicate approval.decided events even under new request_id
        evt_key = f"approval_evt:{self.product_id}:{event_id}"
        _, claimed_evt = self.db.claim_business_operation(
            idempotency_key=evt_key,
            product_id=self.product_id,
            operation="approval_event",
            request_id=request_id,
            response={"approved": approved, "event_id": event_id},
        )
        if not claimed_evt:
            return {
                "status": "handled",
                "summary": f"Duplicate approval event {event_id} ignored idempotently",
            }

        pending = self.db.get_business_operation(
            f"pending_approval:{self.product_id}:{approval_id}"
        )
        if pending is None:
            return {
                "status": "rejected",
                "summary": f"Unknown approval_id {approval_id}",
            }

        ticket_id = pending["ticket_id"]
        if not approved:
            await self.call_service(
                "helpdesk_note",
                {"ticket_id": ticket_id, "note": f"Approval {approval_id} rejected; handing to person."},
            )
            await self.call_service(
                "helpdesk_set_status", {"ticket_id": ticket_id, "status": "with_person"}
            )
            return {
                "status": "handled",
                "summary": f"Approval {approval_id} rejected; escalated {ticket_id} to person with zero money moved",
            }

        await self._execute_payout(
            request_id=request_id,
            ticket_id=ticket_id,
            order_id=pending["order_id"],
            outcome_kind=pending["outcome_kind"],
            payout_cents=int(pending["payout_cents"]),
            free_label=bool(pending["free_label"]),
            reply_text=pending["reply_text"],
            clauses=pending["clauses"],
            line_ids=pending["line_ids"],
        )
        return {
            "status": "handled",
            "summary": f"Approval {approval_id} executed {pending['outcome_kind']} {format_usd(int(pending['payout_cents']))}",
        }

    async def _execute_payout(
        self,
        *,
        request_id: str,
        ticket_id: str,
        order_id: str,
        outcome_kind: str,
        payout_cents: int,
        free_label: bool,
        reply_text: str,
        clauses: list[str],
        line_ids: list[str],
    ) -> None:
        payout_key = f"payout:{self.product_id}:{ticket_id}:{self.policy.version}"
        amount_dollars = float(Decimal(payout_cents) / Decimal(100))
        tool = "payments_refund" if outcome_kind == "refund" else "payments_credit"

        # If payout already confirmed completed in SQLite, do not hit payments again.
        # If a prior attempt timed out after hitting the wire, we retry with the exact same
        # deterministic idempotency_key so the payment service guarantees zero duplicate charge.
        if self.db.get_business_operation(payout_key) is None:
            await self.call_service(
                tool,
                {
                    "order_id": order_id,
                    "line_ids": line_ids,
                    "amount_cents": payout_cents,
                    "amount": amount_dollars,
                    "idempotency_key": payout_key,
                },
            )
            self.db.claim_business_operation(
                idempotency_key=payout_key,
                product_id=self.product_id,
                operation=outcome_kind,
                request_id=request_id,
                response={"payout_cents": payout_cents, "outcome": outcome_kind},
            )

        label_key = f"label:{self.product_id}:{ticket_id}:{self.policy.version}"
        if self.db.get_business_operation(label_key) is None:
            await self.call_service(
                "payments_label",
                {
                    "order_id": order_id,
                    "free": free_label,
                    "idempotency_key": label_key,
                },
            )
            self.db.claim_business_operation(
                idempotency_key=label_key,
                product_id=self.product_id,
                operation="label",
                request_id=request_id,
                response={"free": free_label},
            )

        reply_key = f"payout_reply:{self.product_id}:{ticket_id}:{self.policy.version}"
        if self.db.get_business_operation(reply_key) is None:
            await self.call_service(
                "helpdesk_reply", {"ticket_id": ticket_id, "message": reply_text}
            )
            await self.call_service(
                "helpdesk_set_status", {"ticket_id": ticket_id, "status": "solved"}
            )
            self.db.claim_business_operation(
                idempotency_key=reply_key,
                product_id=self.product_id,
                operation="reply",
                request_id=request_id,
                response={"status": "solved"},
            )
