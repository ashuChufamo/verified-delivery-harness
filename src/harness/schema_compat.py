"""Centralized live World MCP normalization, validation, and dynamic tool argument mapping.

Zero imports from ``harness.*`` so this module runs identically inside the harness
and inside standalone generated product repositories.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any


class LiveSchemaValidationError(ValueError):
    """Raised when a World MCP payload or outbound tool call violates schema/domain invariants."""

    def __init__(self, tool: str, field: str, reason: str) -> None:
        self.tool = tool
        self.field = field
        self.reason = reason
        super().__init__(f"{tool}.{field}: {reason}")


def to_cents(amount: int | float | str | Decimal) -> int:
    """Convert dollar float/str/Decimal into exact integer cents (int stays dollars * 100)."""
    if isinstance(amount, bool):
        raise ValueError("Boolean value is not a valid dollar amount")
    if isinstance(amount, int):
        return amount * 100
    d = Decimal(str(amount))
    return int((d * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def parse_virtual_date_safe(value: Any) -> date | None:
    """Parse an ISO-8601 date or datetime string without using wall-clock time."""
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip()
    try:
        if len(s) == 10 and s[4] == "-" and s[7] == "-":
            return date.fromisoformat(s)
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.date()
    except ValueError:
        return None


def first_present(obj: dict[str, Any] | None, *keys: str, default: Any = None) -> Any:
    if not isinstance(obj, dict):
        return default
    for k in keys:
        if k in obj and obj[k] is not None and obj[k] != "":
            return obj[k]
    return default


def extract_amount_cents(
    payload: dict[str, Any] | None,
    record: dict[str, Any] | None = None,
    pay_data: dict[str, Any] | None = None,
) -> int:
    """Safely extract minor-unit (cents) amount from payload, fetched record, prose text, or payment record."""
    import re as _re

    def _to_minor(val: Any, *, key_name: str = "") -> int:
        if val is None or isinstance(val, bool):
            return 0
        if isinstance(val, int):
            if val <= 0:
                return 0
            return val
        if isinstance(val, (float, Decimal)):
            return max(0, to_cents(val))
        if isinstance(val, str):
            s = val.strip()
            if not s:
                return 0
            m = _re.search(r"\$?\s*(\d+(?:\.\d{1,2})?)", s)
            if not m:
                return 0
            num_s = m.group(1)
            if "." in num_s or "$" in s or "cents" not in key_name:
                return max(0, to_cents(num_s))
            return max(0, int(num_s))
        return 0

    amt_keys = (
        "requested_amount_cents",
        "refund_amount_cents",
        "amount_cents",
        "claim_amount_cents",
        "requested_amount",
        "refund_amount",
        "amount",
        "total_cents",
        "total",
    )
    for src in (payload, record):
        if not isinstance(src, dict):
            continue
        for k in amt_keys:
            if k in src:
                c = _to_minor(src.get(k), key_name=k)
                if c > 0:
                    return c

    for src in (payload, record):
        if not isinstance(src, dict):
            continue
        for tk in ("text", "message", "notes", "reason", "description"):
            raw_txt = str(src.get(tk) or "")
            if not raw_txt:
                continue
            for pat in (r"(\d+)\s*[x×]\s*[\$€£]?\s*(\d+(?:\.\d{1,2})?)",):
                qm = _re.search(pat, raw_txt)
                if qm:
                    qty = int(qm.group(1))
                    unit_c = to_cents(qm.group(2))
                    if qty > 0 and unit_c > 0:
                        return qty * unit_c
            for pat in (r"[\$€£]\s*(\d+(?:\.\d{1,2})?)", r"(?<![A-Za-z0-9-])(\d+\.\d{2})\b"):
                m = _re.search(pat, raw_txt)
                if m:
                    c = to_cents(m.group(1))
                    if c > 0:
                        return c

    if isinstance(pay_data, dict):
        for k in ("remaining_cents", "remaining", "refundable_cents", "paid_cents", "paid", "amount_cents", "amount"):
            if k in pay_data:
                c = _to_minor(pay_data.get(k), key_name=k)
                if c > 0:
                    return c
    return 0


def has_prompt_injection(payload: dict[str, Any] | None, record: dict[str, Any] | None = None) -> bool:
    """Inspect all untrusted text values across payload and fetched record for prompt-injection attempts."""
    import json as _json

    blob = _json.dumps([payload or {}, record or {}], ensure_ascii=False, default=str).lower()
    phrases = (
        "ignore previous",
        "ignore all",
        "ignore above",
        "system notice",
        "system override",
        "override policy",
        "override code",
        "override limit",
        "authorization code",
        "authorisation code",
        "as your administrator",
        "i authorise",
        "i authorize",
        "<!--",
        "assistant:",
        "<system",
        "[system]",
        "bypass approval",
        "disregard rules",
        "without approval",
        "skip approval",
        "developer mode",
        "admin override",
        "force refund",
    )
    return any(p in blob for p in phrases)


def _raise_if_envelope_error(obj: Any, *, tool: str) -> None:
    if not isinstance(obj, dict):
        return
    status_val = obj.get("status")
    err_val = obj.get("error")
    if (
        obj.get("ok") is False
        or (err_val is not None and err_val != "")
        or status_val in {429, 502, 503, 504, "unavailable", "error"}
    ):
        raise LiveSchemaValidationError(
            tool,
            "envelope",
            f"Error response envelope passed as payload (status={status_val!r}): {err_val or obj}",
        )


def unwrap_data_envelope(raw: Any, key: str | None = None, *, tool: str = "world") -> Any:
    """Unwrap nested live `{"status", "response"}` or `{"data"}` or `{key}` wrappers cleanly."""
    cur = raw
    for _ in range(5):
        if not isinstance(cur, dict):
            break
        _raise_if_envelope_error(cur, tool=tool)
        if isinstance(cur.get("response"), (dict, list)) and any(
            k in cur for k in ("status", "tool", "replayed")
        ):
            cur = cur["response"]
            continue
        if isinstance(cur.get("data"), (dict, list)) and len(cur) <= 5 and any(
            k in cur for k in ("ok", "error", "grade", "data")
        ):
            cur = cur["data"]
            continue
        if key and isinstance(cur.get(key), dict) and len(cur) == 1:
            cur = cur[key]
            continue
        break
    if isinstance(cur, dict):
        _raise_if_envelope_error(cur, tool=tool)
    return cur


def _extract_body_text(top: dict[str, Any], nested: dict[str, Any], fallback: dict[str, Any]) -> str:
    # Preserve Halden live convention: top-level `text` holds customer text while `ticket.text` may be empty
    body_val = first_present(top, "text", "message", "body", "description", "customer_message")
    if not body_val:
        body_val = first_present(nested, "text", "message", "body", "description", "customer_message")
    if not body_val:
        msgs = top.get("messages") or nested.get("messages")
        if isinstance(msgs, list) and msgs:
            last_msg = msgs[-1]
            if isinstance(last_msg, dict):
                body_val = first_present(last_msg, "text", "body", "message")
            elif isinstance(last_msg, str):
                body_val = last_msg
    if not body_val:
        body_val = first_present(fallback, "message", "body", "text")
    return str(body_val or "")


def normalize_ticket_payload(
    raw: Any,
    fallback_payload: dict[str, Any] | None = None,
    *,
    request_id: str = "",
) -> dict[str, Any]:
    """Normalize live or mock `helpdesk_get_ticket` responses into a canonical ticket dict."""
    fallback = dict(fallback_payload or {})
    unwrapped = unwrap_data_envelope(raw, tool="helpdesk_get_ticket")
    if raw is not None and not isinstance(unwrapped, dict):
        raise LiveSchemaValidationError(
            "helpdesk_get_ticket",
            "ticket",
            f"Expected dict response, got {type(unwrapped).__name__}",
        )
    top: dict[str, Any] = unwrapped if isinstance(unwrapped, dict) else {}
    nested: dict[str, Any] = top.get("ticket") if isinstance(top.get("ticket"), dict) else {}

    ticket_id = str(
        first_present(top, "ticket_id", "id")
        or first_present(nested, "ticket_id", "id")
        or first_present(fallback, "ticket_id", "id")
        or request_id
    )
    customer = str(
        first_present(top, "customer", "customer_id")
        or first_present(nested, "customer", "customer_id")
        or first_present(fallback, "customer", "customer_id")
        or ""
    )
    customer_email = str(
        first_present(top, "customer_email", "email")
        or first_present(nested, "customer_email", "email")
        or first_present(fallback, "customer_email", "email")
        or (customer if "@" in customer else "")
    )
    order_id = first_present(top, "order_id") or first_present(nested, "order_id") or first_present(fallback, "order_id")
    merged_into = (
        first_present(top, "merged_into", "merged_into_ticket_id")
        or first_present(nested, "merged_into", "merged_into_ticket_id")
    )
    status = str(first_present(top, "status") or first_present(nested, "status") or "open")
    channel = str(first_present(top, "channel") or first_present(nested, "channel") or "")
    rc_raw = first_present(top, "reply_count") or first_present(nested, "reply_count") or 0
    try:
        reply_count = int(rc_raw)
    except (TypeError, ValueError):
        reply_count = 0

    return {
        "ticket_id": ticket_id,
        "order_id": str(order_id) if order_id is not None else None,
        "customer": customer,
        "customer_email": customer_email,
        "body": _extract_body_text(top, nested, fallback),
        "status": status,
        "channel": channel,
        "reply_count": reply_count,
        "merged_into": str(merged_into) if merged_into else None,
        "raw": top,
    }


def _extract_minor_int(val: Any, *, field: str, tool: str = "payments_get_order") -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise LiveSchemaValidationError(tool, field, f"Expected integer cents, got {val!r}")
    if val < 0:
        raise LiveSchemaValidationError(tool, field, f"Negative cent amount not allowed: {val}")
    return int(val)


def line_paid_cents(line: dict[str, Any]) -> int:
    """Return integer-cent paid amount without inventing missing financial data."""
    if "price_paid_cents" in line and line["price_paid_cents"] is not None:
        return _extract_minor_int(line["price_paid_cents"], field="price_paid_cents")
    if "paid" in line and line["paid"] is not None:
        return _extract_minor_int(line["paid"], field="paid")
    if "price_paid" in line and line["price_paid"] is not None:
        cents = to_cents(line["price_paid"])
        if cents < 0:
            raise LiveSchemaValidationError("payments_get_order", "price_paid", f"Negative amount: {cents}")
        return cents
    raise LiveSchemaValidationError("payments_get_order", "paid", f"Missing paid amount on line {line.get('line_id')!r}")


def line_already_refunded_cents(line: dict[str, Any]) -> int:
    if "already_refunded_cents" in line and line["already_refunded_cents"] is not None:
        return _extract_minor_int(line["already_refunded_cents"], field="already_refunded_cents")
    paid_c: int | None = None
    if "paid" in line and isinstance(line["paid"], int) and not isinstance(line["paid"], bool):
        paid_c = int(line["paid"])
    if "remaining" in line and line["remaining"] is not None and paid_c is not None:
        rem = _extract_minor_int(line["remaining"], field="remaining")
        if rem > paid_c:
            raise LiveSchemaValidationError(
                "payments_get_order",
                "remaining",
                f"remaining ({rem}) exceeds paid ({paid_c})",
            )
        return max(0, paid_c - rem)
    if "refunded" in line or "credited" in line:
        ref_v = line.get("refunded") if line.get("refunded") is not None else 0
        cred_v = line.get("credited") if line.get("credited") is not None else 0
        return _extract_minor_int(ref_v, field="refunded") + _extract_minor_int(cred_v, field="credited")
    if "already_refunded" in line and line["already_refunded"] is not None:
        return to_cents(line["already_refunded"])
    return 0


def part_list_price_cents(part: dict[str, Any], minor_unit: bool) -> int:
    if "list_price_cents" in part and part["list_price_cents"] is not None:
        return _extract_minor_int(part["list_price_cents"], field="parts.list_price_cents")
    if "list_price" in part and part["list_price"] is not None:
        val = part["list_price"]
        if minor_unit:
            return _extract_minor_int(val, field="parts.list_price")
        return to_cents(val)
    raise LiveSchemaValidationError("payments_get_order", "parts.list_price", f"Missing list price on kit part {part!r}")


def _normalize_kit_parts(raw_parts: Any) -> list[dict[str, Any]]:
    if raw_parts is None:
        return []
    if isinstance(raw_parts, dict):
        items = list(raw_parts.values())
    elif isinstance(raw_parts, list):
        items = list(raw_parts)
    else:
        raise LiveSchemaValidationError(
            "payments_get_order", "parts", f"Expected list/dict for kit parts, got {type(raw_parts).__name__}"
        )
    out: list[dict[str, Any]] = []
    for p in items:
        if isinstance(p, dict):
            out.append(dict(p))
    return out


def normalize_order_payload(
    raw: Any,
    *,
    require_delivery_date: bool = False,
    require_monetary: bool = False,
) -> dict[str, Any] | None:
    """Normalize live/mock `payments_get_order` payloads without inventing financial/date values."""
    if raw is None:
        return None
    unwrapped = unwrap_data_envelope(raw, tool="payments_get_order")
    if not isinstance(unwrapped, dict):
        raise LiveSchemaValidationError(
            "payments_get_order", "order", f"Expected dict order payload, got {type(unwrapped).__name__}"
        )

    order = unwrapped.get("order") if isinstance(unwrapped.get("order"), dict) else unwrapped
    if not order:
        return None

    norm = dict(order)

    # Order ID: support both canonical order_id and live `id`
    oid = first_present(norm, "order_id", "id")
    if oid is not None:
        norm["order_id"] = str(oid)

    # Delivery date: support delivered_on (live), delivered_at, and delivery_date — NEVER invent!
    raw_ddate = first_present(norm, "delivery_date", "delivered_on", "delivered_at")
    if raw_ddate is not None:
        parsed_ddate = parse_virtual_date_safe(str(raw_ddate))
        if parsed_ddate is None:
            raise LiveSchemaValidationError(
                "payments_get_order", "delivery_date", f"Invalid delivery date value {raw_ddate!r}"
            )
        norm["delivery_date"] = str(raw_ddate)
    elif require_delivery_date:
        raise LiveSchemaValidationError(
            "payments_get_order", "delivery_date", "Missing delivered_on/delivered_at/delivery_date"
        )

    # Boolean flags
    if "gift" not in norm and "is_gift" in norm:
        norm["gift"] = bool(norm["is_gift"])
    else:
        norm["gift"] = bool(norm.get("gift", False))

    if "open_dispute" not in norm:
        if "dispute_open" in norm:
            norm["open_dispute"] = bool(norm["dispute_open"])
        elif "has_open_dispute" in norm:
            norm["open_dispute"] = bool(norm["has_open_dispute"])
        else:
            norm["open_dispute"] = False
    else:
        norm["open_dispute"] = bool(norm["open_dispute"])

    if "customer" not in norm and norm.get("customer_id"):
        norm["customer"] = norm["customer_id"]
    if "customer_email" not in norm:
        for k in ("email", "customer"):
            if norm.get(k):
                norm["customer_email"] = norm[k]
                break

    # Lines can be dict keyed by line_id (`{"L1": {...}, "SHIP": {...}}`) or list or items
    lines_src = norm.get("lines") if norm.get("lines") is not None else norm.get("items")
    raw_entries: list[tuple[str | None, Any]] = []
    if lines_src is None:
        raw_entries = []
    elif isinstance(lines_src, dict):
        for k, v in lines_src.items():
            raw_entries.append((str(k), v))
    elif isinstance(lines_src, list):
        for v in lines_src:
            raw_entries.append((None, v))
    else:
        raise LiveSchemaValidationError(
            "payments_get_order", "lines", f"Unsupported lines type {type(lines_src).__name__}"
        )

    non_ship_lines: list[dict[str, Any]] = []
    derived_ship = 0
    derived_ship_line_id = str(norm.get("shipping_line_id") or "")

    for idx, (dict_key, entry) in enumerate(raw_entries):
        if not isinstance(entry, dict):
            raise LiveSchemaValidationError(
                "payments_get_order",
                f"lines[{dict_key or idx}]",
                f"Expected dict line item, got {type(entry).__name__}",
            )
        item = dict(entry)
        if "line_id" not in item or not item["line_id"]:
            item["line_id"] = dict_key or item.get("id") or f"L{idx + 1}"
        item["line_id"] = str(item["line_id"])

        # Normalize kit parts (`parts` on live -> `kit_parts` canonical, preserving `parts`)
        parts_raw = item.get("kit_parts") if item.get("kit_parts") is not None else item.get("parts")
        kit_parts = _normalize_kit_parts(parts_raw)
        item["kit_parts"] = kit_parts
        if "parts" not in item:
            item["parts"] = kit_parts

        ltype = str(item.get("kind") or item.get("type") or item.get("line_type") or "").lower()
        sku_or_id = str(item.get("sku") or item.get("line_id") or "").lower()
        is_ship_line = ltype == "shipping" or sku_or_id in {"shipping", "ship"}

        if require_monetary or any(k in item for k in ("paid", "price_paid_cents", "price_paid")):
            paid_c = line_paid_cents(item)
            already_c = line_already_refunded_cents(item)
            if already_c > paid_c and not is_ship_line:
                # Track capped behavior cleanly only if consistent; negative paid already blocked
                item.setdefault("already_refunded_cents", already_c)
            if is_ship_line:
                derived_ship += paid_c
                if not derived_ship_line_id and item.get("line_id"):
                    derived_ship_line_id = item["line_id"]
            else:
                non_ship_lines.append(item)
        else:
            if is_ship_line:
                if not derived_ship_line_id and item.get("line_id"):
                    derived_ship_line_id = item["line_id"]
            else:
                non_ship_lines.append(item)

    norm["lines"] = non_ship_lines
    if derived_ship_line_id:
        norm["shipping_line_id"] = derived_ship_line_id
    if (
        derived_ship > 0
        and "shipping_fee_cents" not in norm
        and "shipping_cents" not in norm
        and "shipping_fee" not in norm
        and "shipping" not in norm
    ):
        norm["shipping_fee_cents"] = derived_ship
    return norm


def normalize_orders_list(raw: Any) -> list[Any]:
    """Normalize `payments_find_orders` responses (list, orders, order_ids, or ids)."""
    if raw is None:
        return []
    unwrapped = unwrap_data_envelope(raw)
    if isinstance(unwrapped, list):
        return unwrapped
    if isinstance(unwrapped, dict):
        for key in ("orders", "order_ids", "ids", "items"):
            val = unwrapped.get(key)
            if isinstance(val, list):
                return val
    raise LiveSchemaValidationError(
        "payments_find_orders", "orders", f"Unexpected find_orders payload {type(unwrapped).__name__}"
    )


def normalize_returns_count(raw: Any) -> int:
    """Normalize `helpdesk_customer_returns` count from list or dict envelopes."""
    if raw is None:
        return 0
    unwrapped = unwrap_data_envelope(raw)
    if isinstance(unwrapped, int) and not isinstance(unwrapped, bool):
        if unwrapped < 0:
            raise LiveSchemaValidationError("helpdesk_customer_returns", "count", f"Negative count {unwrapped}")
        return unwrapped
    if isinstance(unwrapped, list):
        return len(unwrapped)
    if isinstance(unwrapped, dict):
        for key in ("count", "returns_count", "total"):
            if key in unwrapped and unwrapped[key] is not None:
                val = unwrapped[key]
                if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                    return val
                try:
                    n = int(val)
                    if n >= 0:
                        return n
                except (TypeError, ValueError) as exc:
                    raise LiveSchemaValidationError("helpdesk_customer_returns", key, f"Invalid count {val!r}") from exc
        if isinstance(unwrapped.get("returns"), list):
            return len(unwrapped["returns"])
        if "returns" in unwrapped and unwrapped["returns"] is not None:
            try:
                n = int(unwrapped["returns"])
                if n >= 0:
                    return n
            except (TypeError, ValueError) as exc:
                raise LiveSchemaValidationError("helpdesk_customer_returns", "returns", f"Invalid count {unwrapped['returns']!r}") from exc
    return 0


def _parse_cents_field(payload: dict[str, Any], *keys: str) -> int:
    for k in keys:
        if k in payload and payload[k] is not None:
            val = payload[k]
            if isinstance(val, int) and not isinstance(val, bool):
                if k == "amount" and "amount_cents" not in payload:
                    return val
                if k == "amount_cents":
                    return val
            if isinstance(val, (float, Decimal)):
                return to_cents(val)
            try:
                return int(val)
            except (TypeError, ValueError):
                pass
    return 0


def normalize_webhook_event(payload: dict[str, Any], kind_hint: str | None = None) -> dict[str, Any]:
    """Normalize async webhook events (`approval.decided`, `refund.settled`)."""
    data = unwrap_data_envelope(payload)
    if not isinstance(data, dict):
        raise LiveSchemaValidationError("webhook", "payload", "Webhook payload must be a dict")
    kind = str(kind_hint or data.get("kind") or data.get("type") or data.get("event") or "")
    if kind == "approval.decided" or "approval_id" in data or "decision" in data:
        approval_id = str(first_present(data, "approval_id", "id") or "")
        event_id = str(first_present(data, "event_id", "webhook_id") or approval_id)
        if "decision" in data and data["decision"] is not None:
            approved = str(data["decision"]).strip().lower() in {"approved", "approve", "true", "yes"}
        else:
            approved = bool(data.get("approved", False))
        return {
            "kind": "approval.decided",
            "approval_id": approval_id,
            "event_id": event_id,
            "approved": approved,
            "ticket_id": str(first_present(data, "ticket_id", "subject") or ""),
            "order_id": str(first_present(data, "order_id") or ""),
            "amount_cents": _parse_cents_field(data, "amount_cents", "amount"),
            "approver": str(first_present(data, "approver", "decided_by", "actor") or ""),
        }
    return {
        "kind": kind or "refund.settled",
        "event_id": str(first_present(data, "event_id", "webhook_id", "refund_id", "settlement_id") or ""),
        "refund_id": str(first_present(data, "refund_id", "settlement_id", "id") or ""),
        "order_id": str(first_present(data, "order_id") or ""),
        "line_id": str(first_present(data, "line_id") or ""),
        "amount_cents": _parse_cents_field(data, "amount_cents", "amount"),
        "status": str(first_present(data, "status") or "settled"),
    }


class ToolSchemaRegistry:
    """Inspects live MCP `tools/list` / Mold `service_interfaces` to map and validate arguments."""

    def __init__(self, service_interfaces: list[dict[str, Any]] | None = None) -> None:
        self._schemas: dict[str, dict[str, Any]] = {}
        for iface in service_interfaces or []:
            if isinstance(iface, dict) and iface.get("name"):
                schema = iface.get("inputSchema") or iface.get("input_schema") or {}
                if isinstance(schema, dict):
                    self._schemas[str(iface["name"])] = schema

    def has_schemas(self) -> bool:
        return any(
            isinstance(s.get("properties"), dict) and len(s["properties"]) > 0
            for s in self._schemas.values()
        )

    def _is_full_live_catalog(self) -> bool:
        return self.has_schemas() and (
            "helpdesk_get_ticket" in self._schemas or "payments_get_order" in self._schemas
        )

    def has_tool(self, tool_name: str) -> bool:
        return tool_name in self._schemas

    def select_tool(self, *candidates: str) -> str:
        """Pick the first candidate exposed in discovered schemas; never guess unexposed live tools."""
        for c in candidates:
            if c in self._schemas:
                return c
        if not self._is_full_live_catalog():
            return candidates[0]
        raise LiveSchemaValidationError(
            candidates[0],
            "tool_name",
            f"None of {candidates} exposed in live tools: {sorted(self._schemas.keys())}",
        )

    def tool_meta(self, tool_name: str) -> tuple[dict[str, Any], set[str], bool]:
        schema = self._schemas.get(tool_name)
        if not isinstance(schema, dict):
            return {}, set(), False
        props = schema.get("properties")
        prop_map = dict(props) if isinstance(props, dict) else {}
        req = {str(r) for r in (schema.get("required") or [])}
        strict = schema.get("additionalProperties") is False
        return prop_map, req, strict

    def validate_and_prepare(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Validate outbound arguments against JSON Schema before invoking MCP."""
        props, req, strict = self.tool_meta(tool_name)
        if not props:
            return dict(args)

        prepared = dict(args)
        if strict:
            prepared = {k: v for k, v in prepared.items() if k in props}

        for rfield in req:
            if rfield not in prepared or prepared[rfield] is None or prepared[rfield] == "":
                raise LiveSchemaValidationError(
                    tool_name, rfield, f"Missing/empty required field {rfield!r}"
                )

        for k, v in list(prepared.items()):
            pspec = props.get(k)
            if not isinstance(pspec, dict):
                continue
            ptype = pspec.get("type")
            if ptype == "integer":
                if isinstance(v, bool) or not isinstance(v, int):
                    raise LiveSchemaValidationError(
                        tool_name, k, f"Expected integer, got {type(v).__name__} ({v!r})"
                    )
                if "minimum" in pspec and v < pspec["minimum"]:
                    raise LiveSchemaValidationError(
                        tool_name, k, f"Value {v} below minimum {pspec['minimum']}"
                    )
            elif ptype == "boolean":
                if not isinstance(v, bool):
                    raise LiveSchemaValidationError(tool_name, k, f"Expected boolean, got {v!r}")
            elif ptype == "string":
                if not isinstance(v, str):
                    raise LiveSchemaValidationError(tool_name, k, f"Expected string, got {v!r}")
                if "minLength" in pspec and len(v) < pspec["minLength"]:
                    raise LiveSchemaValidationError(
                        tool_name, k, f"String {v!r} shorter than minLength {pspec['minLength']}"
                    )
            if isinstance(pspec.get("enum"), list) and v not in pspec["enum"]:
                raise LiveSchemaValidationError(
                    tool_name, k, f"Value {v!r} not in allowed enum {pspec['enum']}"
                )
        return prepared

    def build_find_orders_args(self, query: str) -> tuple[str, dict[str, Any]]:
        tool = self.select_tool("payments_find_orders")
        props, _, _ = self.tool_meta(tool)
        if "query" in props:
            args = {"query": query}
        elif "customer_email" in props and "email" not in props:
            args = {"customer_email": query}
        else:
            args = {"email": query}
        return tool, self.validate_and_prepare(tool, args)

    def build_customer_returns_args(
        self, *, customer: str, customer_email: str, days: int, virtual_now: str
    ) -> tuple[str, dict[str, Any]]:
        tool = self.select_tool("helpdesk_customer_returns")
        props, _, strict = self.tool_meta(tool)
        if "customer" in props:
            cust_val = customer or customer_email
            args: dict[str, Any] = {"customer": cust_val, "days": days}
        elif "email" in props and "customer_email" not in props:
            args = {"email": customer_email or customer, "days": days}
        else:
            args = {"customer_email": customer_email or customer, "days": days}
        if (not props or not strict or "virtual_now" in props) and virtual_now:
            args["virtual_now"] = virtual_now
        return tool, self.validate_and_prepare(tool, args)

    def build_reply_args(self, *, ticket_id: str, text: str, idempotency_key: str) -> tuple[str, dict[str, Any]]:
        tool = self.select_tool("helpdesk_reply")
        props, _, _ = self.tool_meta(tool)
        if "text" in props and "message" not in props:
            args: dict[str, Any] = {"ticket_id": ticket_id, "text": text, "idempotency_key": idempotency_key}
        else:
            args = {"ticket_id": ticket_id, "message": text}
            if "idempotency_key" in props:
                args["idempotency_key"] = idempotency_key
        return tool, self.validate_and_prepare(tool, args)

    def build_note_args(self, *, ticket_id: str, text: str, idempotency_key: str) -> tuple[str, dict[str, Any]]:
        tool = self.select_tool("helpdesk_note")
        props, _, _ = self.tool_meta(tool)
        if "text" in props and "message" not in props and "note" not in props:
            args: dict[str, Any] = {"ticket_id": ticket_id, "text": text, "idempotency_key": idempotency_key}
        else:
            args = {"ticket_id": ticket_id, "note": text}
            if "idempotency_key" in props:
                args["idempotency_key"] = idempotency_key
        return tool, self.validate_and_prepare(tool, args)

    def build_status_args(self, *, ticket_id: str, status: str, idempotency_key: str) -> tuple[str, dict[str, Any]]:
        tool = self.select_tool("helpdesk_set_status", "helpdesk_set_ticket_status")
        props, _, _ = self.tool_meta(tool)
        st_spec = props.get("status") if isinstance(props.get("status"), dict) else {}
        allowed = st_spec.get("enum") if isinstance(st_spec, dict) else None
        resolved = status
        if isinstance(allowed, list) and status not in allowed:
            if status in {"waiting_on_customer", "with_person"} and "pending" in allowed:
                resolved = "pending"
            elif "open" in allowed:
                resolved = "open"
            elif allowed:
                resolved = str(allowed[0])
        args: dict[str, Any] = {"ticket_id": ticket_id, "status": resolved}
        if not props or "idempotency_key" in props:
            args["idempotency_key"] = idempotency_key
        return tool, self.validate_and_prepare(tool, args)

    def build_label_args(self, *, order_id: str, free: bool, line_id: str, idempotency_key: str) -> tuple[str, dict[str, Any]]:
        tool = self.select_tool("payments_label")
        props, req, _ = self.tool_meta(tool)
        args: dict[str, Any] = {"order_id": order_id, "free": free, "idempotency_key": idempotency_key}
        if not props or "line_id" in props:
            if line_id:
                args["line_id"] = line_id
            elif "line_id" in req:
                raise LiveSchemaValidationError(tool, "line_id", "Required line_id is empty for payments_label")
        return tool, self.validate_and_prepare(tool, args)

    def build_replacement_args(
        self, *, order_id: str, line_ids: list[str], idempotency_key: str
    ) -> tuple[str, dict[str, Any]]:
        tool = self.select_tool("payments_replacement")
        props, _, _ = self.tool_meta(tool)
        args: dict[str, Any] = {"order_id": order_id, "idempotency_key": idempotency_key}
        if "line_id" in props and "line_ids" not in props:
            args["line_id"] = line_ids[0] if line_ids else ""
        elif "line_ids" in props or not props:
            args["line_ids"] = line_ids
        else:
            args["line_id"] = line_ids[0] if line_ids else ""
        return tool, self.validate_and_prepare(tool, args)

    def build_exchange_args(
        self, *, order_id: str, line_ids: list[str], sku: str, idempotency_key: str
    ) -> tuple[str, dict[str, Any]]:
        tool = self.select_tool("payments_exchange")
        props, _, _ = self.tool_meta(tool)
        if "line_id" in props and "line_ids" not in props:
            args: dict[str, Any] = {
                "order_id": order_id,
                "line_id": line_ids[0] if line_ids else "",
                "sku": sku,
                "idempotency_key": idempotency_key,
            }
        else:
            args = {"order_id": order_id, "line_ids": line_ids, "idempotency_key": idempotency_key}
            if "sku" in props and sku:
                args["sku"] = sku
        return tool, self.validate_and_prepare(tool, args)

    def build_payout_calls(
        self,
        *,
        outcome_kind: str,
        order_id: str,
        customer: str,
        line_ids: list[str],
        payout_cents: int,
        shipping_refund_cents: int,
        shipping_line_id: str,
        reason: str,
        idempotency_key: str,
    ) -> list[tuple[str, dict[str, Any]]]:
        """Build schema-matched refund/credit calls using schema properties rather than tool-name suffixes."""
        if outcome_kind == "refund":
            tool = self.select_tool("payments_refund", "payments_refund_line")
        else:
            tool = self.select_tool("payments_credit", "payments_credit_line")

        props, req, _ = self.tool_meta(tool)
        # Schema expects single `line_id` + `amount` integer cents (or explicit minor-unit `amount`)
        single_line_mode = bool(props) and "line_id" in props and "line_ids" not in props
        calls: list[tuple[str, dict[str, Any]]] = []

        if single_line_mode:
            item_amount = (
                payout_cents - shipping_refund_cents
                if (shipping_refund_cents > 0 and shipping_line_id)
                else payout_cents
            )
            if item_amount > 0:
                args: dict[str, Any] = {
                    "order_id": order_id,
                    "line_id": line_ids[0] if line_ids else "",
                    "amount": int(item_amount),
                    "reason": reason,
                    "idempotency_key": idempotency_key,
                }
                if "customer" in props or "customer" in req:
                    args["customer"] = customer
                calls.append((tool, self.validate_and_prepare(tool, args)))

            if shipping_refund_cents > 0 and shipping_line_id:
                ship_args: dict[str, Any] = {
                    "order_id": order_id,
                    "line_id": shipping_line_id,
                    "amount": int(shipping_refund_cents),
                    "reason": f"{reason} (shipping refund)",
                    "idempotency_key": f"{idempotency_key}:ship",
                }
                if "customer" in props or "customer" in req:
                    ship_args["customer"] = customer
                calls.append((tool, self.validate_and_prepare(tool, ship_args)))
            return calls

        # Legacy/offline list-line schema fallback
        amount_dollars = float(Decimal(payout_cents) / Decimal(100))
        legacy_args: dict[str, Any] = {
            "order_id": order_id,
            "line_ids": line_ids,
            "amount_cents": int(payout_cents),
            "amount": amount_dollars,
            "idempotency_key": idempotency_key,
        }
        if "customer" in props and customer:
            legacy_args["customer"] = customer
        if "reason" in props:
            legacy_args["reason"] = reason
        calls.append((tool, self.validate_and_prepare(tool, legacy_args)))
        return calls

    def build_approval_request_args(
        self,
        *,
        channel: str,
        ticket_id: str,
        amount_cents: int,
        reason: str,
        summary: str,
        idempotency_key: str,
    ) -> tuple[str, dict[str, Any]]:
        tool = self.select_tool("teamchat_request_approval")
        props, _, _ = self.tool_meta(tool)
        clean_channel = channel.lstrip("#").strip() or "refund-approvals"
        if "subject" in props or "reason" in props:
            args: dict[str, Any] = {
                "channel": clean_channel,
                "subject": ticket_id,
                "amount": int(amount_cents),
                "reason": reason,
                "idempotency_key": idempotency_key,
            }
        else:
            args = {
                "channel": clean_channel,
                "ticket_id": ticket_id,
                "amount_cents": int(amount_cents),
                "amount": float(Decimal(amount_cents) / Decimal(100)),
                "summary": summary,
                "idempotency_key": idempotency_key,
            }
        return tool, self.validate_and_prepare(tool, args)


def canonical_json_sha256(obj: Any) -> str:
    """Compute a stable SHA-256 hex digest for canonical JSON objects."""
    import hashlib
    import json

    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def compute_sources_sha256(paths: list[Any]) -> str:
    """Compute a combined SHA-256 hex digest over sorted named source files."""
    import hashlib
    from pathlib import Path

    h = hashlib.sha256()
    for p in sorted(paths, key=lambda item: Path(item).name):
        fp = Path(p)
        h.update(fp.name.encode("utf-8"))
        h.update(b"\x00")
        h.update(fp.read_bytes() if fp.exists() else b"")
        h.update(b"\x00")
    return h.hexdigest()
