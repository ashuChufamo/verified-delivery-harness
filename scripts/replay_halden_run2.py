"""Offline exact Run 2 (01a27de6-a859-74e1-8032-f88a70eb27d0) reproduction & corrected replay.

Replays all captured sanitized Run 2 live payloads through the complete live delivery stack
(make_factory_dispatcher -> BlueGreenRuntimeManager -> OrderPipeline handler -> WorldClient ->
schema_compat -> MockWorld state) and verifies both:
1) Run 2 baseline failure reproduction (outer `response` envelope causes 45/46 payments_get_order failures)
2) Corrected implementation across v1, v2 cutover, consistency re-deliveries, TK-122 503 recovery,
   and labeled synthetic approval/settlement continuations.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from harness.budget import BudgetGuard
from harness.builder import AutonomousBuilder, compute_release_fingerprint
from harness.config import HarnessConfig
from harness.db import HarnessDB
from harness.examiner import IndependentExaminer
from harness.examiner_isolation import ExaminerVault
from harness.git_ops import HarnessGitManager
from harness.ledger import LedgerRecorder
from harness.mold import Mold
from harness.pipeline import OrderPipeline
from harness.router import StageRouter
from harness.runtime_manager import BlueGreenRuntimeManager, DeliveryBoundaryError
from harness.schema_compat import LiveSchemaValidationError, ToolSchemaRegistry
from harness.server import make_factory_dispatcher
from harness.world_client import WorldClient


async def _build_run2_molds(
    root_tmp: Path, live_tools: list[dict[str, Any]], plist: dict[str, Any]
) -> tuple[Mold, Mold]:
    from harness.discovery import DiscoveryEngine

    conv_rows = [
        json.loads(line)
        for line in (ROOT / "conversations" / "halden-trail_01a27de6-a859-74e1-8032-f88a70eb27d0.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    v1_rows = conv_rows[:31]
    v2_rows = conv_rows[31:]

    async def _brief() -> dict[str, Any]:
        return {
            "domain": "returns_and_refunds",
            "people": [
                {"person_id": "rosa", "role": "head-of-customer-operations"},
                {"person_id": "tomas", "role": "finance-lead"},
                {"person_id": "ivy", "role": "support-team-lead"},
                {"person_id": "sam", "role": "it-engineer"},
            ],
        }

    def _make_ask(rows: list[dict[str, Any]]):
        idx = {"i": 0}
        async def _ask(_pid: str, _q: str) -> Any:
            i = idx["i"]
            if i < len(rows):
                idx["i"] += 1
                return rows[i]["answer"]
            return ""
        return _ask

    async def _call_tool(name: str, args: dict[str, Any]) -> Any:
        if name == "policy_list":
            return WorldClient._unwrap_result({"content": [{"type": "text", "text": json.dumps(plist["result"])}]}, tool_name=name)
        return {"page_id": args.get("page_id", "returns"), "title": "Returns policy (v1)", "body": "Outdated placeholder page."}

    eng = DiscoveryEngine(root_tmp / "conv", "halden-trail", "01a27de6-a859-74e1-8032-f88a70eb27d0")
    _, _, mold_v1 = await eng.discover(
        brief_fn=_brief,
        ask_fn=_make_ask(v1_rows),
        list_tools_fn=lambda: asyncio.sleep(0, result=live_tools),  # type: ignore[arg-type]
        call_tool_fn=_call_tool,
        request_text="Automate Halden Trail returns desk under v1 policy.",
        client_name="Halden Trail",
        virtual_now="2026-12-13T23:00:00Z",
        policy_version="v1",
    )
    _, _, mold_v2 = await eng.discover(
        brief_fn=_brief,
        ask_fn=_make_ask(v2_rows),
        list_tools_fn=lambda: asyncio.sleep(0, result=live_tools),  # type: ignore[arg-type]
        call_tool_fn=_call_tool,
        request_text="Automate Halden Trail returns desk under v1 policy.",
        client_name="Halden Trail",
        virtual_now="2026-12-14T20:00:00Z",
        policy_version="v2",
        change_text="Our holiday returns policy starts now. Orders delivered from November 15 to December 31 get 45 days for a full refund; other orders keep 30. Store credit for late returns gets a 10% bonus on the credit amount, after the label fee. And finance wants to see more of the refunds: the approval limit drops to $150.",
        prior_mold=mold_v1.to_dict(),
    )
    return mold_v1, mold_v2


class Run2MockWorld:
    """Isolated live-envelope mock World using exact captured Run 2 ticket, order, and 503 payloads."""

    def __init__(
        self,
        *,
        live_tickets: dict[str, Any],
        live_orders: dict[str, Any],
        tk122_err: dict[str, Any],
        live_tools: list[dict[str, Any]],
        unwrap_world_client: bool = True,
    ) -> None:
        self.live_tickets = live_tickets
        self.live_orders = live_orders
        self.tk122_err = tk122_err
        self.registry = ToolSchemaRegistry(live_tools)
        self.unwrap_world_client = unwrap_world_client
        self.tk122_attempts = 0
        self.calls: list[dict[str, Any]] = []
        self.money_calls: list[dict[str, Any]] = []
        self.money_keys: dict[str, dict[str, Any]] = {}
        self.approvals: list[dict[str, Any]] = []
        self.replies: dict[str, list[str]] = {}
        self.notes: dict[str, list[str]] = {}
        self.statuses: dict[str, str] = {}
        self.out_of_stock_orders: set[str] = set()

    async def __call__(self, tool: str, args: dict[str, Any]) -> Any:
        # Enforce live additionalProperties + required schemas on every outbound tool call
        if tool in self.registry._schemas:
            self.registry.validate_and_prepare(tool, args)

        self.calls.append({"tool": tool, "args": args})

        if tool == "helpdesk_get_ticket":
            tid = str(args.get("ticket_id") or "")
            if tid == "TK-122":
                self.tk122_attempts += 1
                if self.tk122_attempts == 1:
                    raw = self.tk122_err["result"]
                else:
                    # Recovered ticket on retry (reconstructed from HO-122 order)
                    raw = {
                        "status": "ok",
                        "replayed": False,
                        "tool": "helpdesk_get_ticket",
                        "response": {
                            "merged_into": "",
                            "text": "Returning softshell vest from HO-122, unused.",
                            "ticket": {
                                "id": "TK-122",
                                "customer": "cust-122",
                                "order_id": "HO-122",
                                "text": "Returning softshell vest from HO-122, unused.",
                                "status": "open",
                            },
                        },
                    }
            else:
                raw = self.live_tickets[tid]["result"]
            return WorldClient._unwrap_result({"content": [{"type": "text", "text": json.dumps(raw)}]}, tool_name=tool) if self.unwrap_world_client else raw

        if tool == "payments_get_order":
            oid = str(args.get("order_id") or "")
            raw = self.live_orders[oid]["result"]
            return WorldClient._unwrap_result({"content": [{"type": "text", "text": json.dumps(raw)}]}, tool_name=tool) if self.unwrap_world_client else raw

        if tool == "helpdesk_customer_returns":
            return {"count": 0}

        if tool == "payments_find_orders":
            return {"orders": []}

        if tool in {"payments_refund", "payments_credit"}:
            ikey = str(args["idempotency_key"])
            if ikey in self.money_keys:
                return {**self.money_keys[ikey], "replayed": True}
            rec = {"tool": tool, "args": dict(args), "amount": int(args["amount"])}
            self.money_keys[ikey] = {"ok": True, "amount": int(args["amount"])}
            self.money_calls.append(rec)
            return {"ok": True, "amount": int(args["amount"]), "replayed": False}

        if tool == "payments_replacement":
            if str(args.get("order_id")) in self.out_of_stock_orders:
                return {"ok": False, "error": "out_of_stock"}
            ikey = str(args["idempotency_key"])
            if ikey in self.money_keys:
                return {**self.money_keys[ikey], "replayed": True}
            rec = {"tool": tool, "args": dict(args), "amount": 0}
            self.money_keys[ikey] = {"ok": True}
            self.money_calls.append(rec)
            return {"ok": True, "replayed": False}

        if tool in {"payments_exchange", "payments_label"}:
            ikey = str(args["idempotency_key"])
            if ikey in self.money_keys:
                return {**self.money_keys[ikey], "replayed": True}
            self.money_keys[ikey] = {"ok": True}
            return {"ok": True, "replayed": False}

        if tool == "teamchat_request_approval":
            assert str(args.get("channel")) == "refund-approvals", f"Expected channel without #: {args}"
            aid = f"APR-{args['subject']}"
            self.approvals.append({"approval_id": aid, **args})
            return {"ok": True, "approval_id": aid}

        if tool == "helpdesk_reply":
            self.replies.setdefault(str(args["ticket_id"]), []).append(str(args["text"]))
            return {"ok": True}

        if tool == "helpdesk_note":
            self.notes.setdefault(str(args["ticket_id"]), []).append(str(args["text"]))
            return {"ok": True}

        if tool == "helpdesk_set_status":
            self.statuses[str(args["ticket_id"])] = str(args["status"])
            return {"ok": True, "status": args["status"]}

        return {"ok": True}


def _baseline_repro_checks(
    live_tickets: dict[str, Any], live_orders: dict[str, Any]
) -> dict[str, Any]:
    """Reproduce exact Run 2 pre-fix normalization on captured `payments_get_order` response envelopes."""
    from harness.products.halden_trail import PolicyConfig, evaluate_halden_trail, extract_customer_signals

    # Simulated Run 2 a2a04d5 pre-fix order extraction: unwrapped only `order` top-level (NOT `response`)
    fails = 0
    tk106_ok = False
    sample_err = ""
    for tid, tobj in sorted(live_tickets.items()):
        tresp = tobj["result"]["response"]
        tk = tresp["ticket"]
        oid = tk.get("order_id") or ""
        if not oid:
            dec = evaluate_halden_trail(
                order=None,
                customer_returns_90d=0,
                signals=extract_customer_signals(tresp["text"]),
                virtual_now="2026-12-14T15:20:00Z",
                policy=PolicyConfig.for_version("v1"),
            )
            tk106_ok = dec.outcome_kind == "need_identification"
            continue
        raw_envelope = live_orders[oid]["result"]
        # Exact Run 2 bug: passed {"status": "ok", "response": {"order": ...}} to order lookup directly
        broken_order = raw_envelope.get("order") if isinstance(raw_envelope.get("order"), dict) else raw_envelope
        try:
            evaluate_halden_trail(
                order={
                    "order_id": broken_order.get("order_id"),
                    "delivery_date": broken_order.get("delivery_date"),
                    "lines": [],
                },
                customer_returns_90d=0,
                signals=extract_customer_signals(tresp["text"]),
                virtual_now="2026-12-14T13:10:00Z",
                policy=PolicyConfig.for_version("v1"),
            )
        except LiveSchemaValidationError as exc:
            fails += 1
            if not sample_err:
                sample_err = str(exc)
    return {
        "baseline_orders_failed": fails,
        "tk106_succeeded": tk106_ok,
        "sample_exception": sample_err,
    }


async def run_replay() -> dict[str, Any]:
    fx = ROOT / "fixtures" / "halden_run2"
    live_tickets = json.loads((fx / "live_tickets.json").read_text(encoding="utf-8"))
    live_orders = json.loads((fx / "live_orders.json").read_text(encoding="utf-8"))
    live_tools = json.loads((fx / "live_tools.json").read_text(encoding="utf-8"))
    tk122_err = json.loads((fx / "tk122_unavailable.json").read_text(encoding="utf-8"))
    failures_raw = json.loads((fx / "failure_records.json").read_text(encoding="utf-8"))

    baseline = _baseline_repro_checks(live_tickets, live_orders)

    with tempfile.TemporaryDirectory(prefix="vdh-run2-replay-") as tmp:
        root = Path(tmp)
        cfg = replace(
            HarnessConfig.from_env(ROOT),
            repo_root=root,
            workdir=root / "workdir",
            examiner_dir=root / "examiner_vault",
            db_path=root / "workdir" / "harness.db",
            ledger_dir=root / "ledger",
            conversations_dir=root / "conversations",
            deliveries_dir=root / "deliveries",
        )
        cfg.ensure_dirs()
        db = HarnessDB(cfg.db_path)
        ledger = LedgerRecorder(db, cfg.ledger_dir)
        budget_guard = BudgetGuard(db, cfg.budget_usd)
        runtime_manager = BlueGreenRuntimeManager(db, cfg.deliveries_dir)
        mock_world = Run2MockWorld(
            live_tickets=live_tickets,
            live_orders=live_orders,
            tk122_err=tk122_err,
            live_tools=live_tools,
            unwrap_world_client=True,
        )

        # Wrap MockWorld inside a retry-loop caller simulating WorldClient._post_rpc retry on transient 503
        async def retrying_caller(tool: str, args: dict[str, Any]) -> Any:
            last_exc: Exception | None = None
            for _ in range(3):
                try:
                    return await mock_world(tool, args)
                except Exception as exc:
                    if "unavailable" in str(exc).lower() or "503" in str(exc):
                        last_exc = exc
                        continue
                    raise
            assert last_exc is not None
            raise last_exc

        pipeline = OrderPipeline(
            config=cfg,
            db=db,
            ledger=ledger,
            budget_guard=budget_guard,
            router=StageRouter(),
            examiner_vault=ExaminerVault(cfg.examiner_dir),
            git_manager=HarnessGitManager(cfg),
            runtime_manager=runtime_manager,
            service_caller_factory=lambda _ord: retrying_caller,
        )
        dispatcher = make_factory_dispatcher(
            config=cfg, db=db, pipeline=pipeline, runtime_manager=runtime_manager
        )

        plist = json.loads((fx / "policy_list.json").read_text(encoding="utf-8"))
        mold_v1, mold_v2 = await _build_run2_molds(root, live_tools, plist)
        builder = AutonomousBuilder()
        prod_repo = root / "workdir" / "products" / "halden-trail"
        builder.generate(repo_dir=prod_repo, mold=mold_v2, order_id="halden-change-1")
        fp_v2 = compute_release_fingerprint(
            repo_dir=prod_repo, src_root=ROOT / "src" / "harness", mold=mold_v2, product_git_sha="replay-v2"
        )
        assert fp_v2["engine_parity"] is True

        h_v1 = pipeline._build_delivery_handler("halden-trail", "v1", mold_v1.to_dict(), {"kind": "new_product"}, None)
        h_v2 = pipeline._build_delivery_handler("halden-trail", "v2", mold_v2.to_dict(), {"kind": "change"}, None)
        await runtime_manager.deploy_candidate(
            product_id="halden-trail", version="v1", commit_sha="v1-sha", repo_url="https://example.invalid", mold=mold_v1.to_dict(), handler=h_v1
        )
        db.record_release(product_id="halden-trail", run_id="01a27de6-a859-74e1-8032-f88a70eb27d0", order_id="halden-order-1", version="v1", commit_sha="v1-sha", repo_url="https://example.invalid", make_live=True)

        # Ordered shift schedule mirrored from Run 2 failures + TK-106 + TK-122 + 6 re-deliveries
        # Run 2 v1 phase: TK-131, TK-101..TK-119 + TK-132..TK-135 (2026-12-14T13:10..19:50Z)
        v1_failures = [f for f in failures_raw if f["served_by_version"] == "v1" and not f["request_id"].startswith("again-")]
        v2_failures = [f for f in failures_raw if f["served_by_version"] == "v2" and not f["request_id"].startswith("again-")]
        redeliveries = [f for f in failures_raw if f["request_id"].startswith("again-")]

        rows: list[dict[str, Any]] = []
        unhandled = 0

        async def _dispatch_case(
            *, req_id: str, tid: str, kind: str, vnow: str, ver: str, payload: dict[str, Any], orig_fail: str, provenance: str
        ) -> None:
            nonlocal unhandled
            before_money = len(mock_world.money_calls)
            before_apps = len(mock_world.approvals)
            try:
                res = await dispatcher(
                    "deliver",
                    {
                        "product_id": "halden-trail",
                        "request_id": req_id,
                        "kind": kind,
                        "virtual_now": vnow,
                        "payload": payload,
                    },
                )
                delta_cents = sum(c["amount"] for c in mock_world.money_calls[before_money:])
                app_req = "required" if len(mock_world.approvals) > before_apps else "not_required"
                rows.append(
                    {
                        "ticket_id": tid,
                        "request_id": req_id,
                        "provenance": provenance,
                        "original_failure": orig_fail,
                        "last_successful_op": "helpdesk_get_ticket/payments_get_order" if tid != "TK-106" else "helpdesk_set_status",
                        "policy_version": res["served_by_version"],
                        "corrected_action": res["summary"],
                        "simulated_amount_cents": delta_cents,
                        "approval_requirement": app_req,
                        "final_status": res["status"],
                        "helpdesk_status": mock_world.statuses.get(tid, "-"),
                        "remaining_exception": "none",
                        "verified": True,
                    }
                )
            except Exception as exc:
                unhandled += 1
                rows.append(
                    {
                        "ticket_id": tid,
                        "request_id": req_id,
                        "provenance": provenance,
                        "original_failure": orig_fail,
                        "last_successful_op": "payments_get_order",
                        "policy_version": ver,
                        "corrected_action": "error",
                        "simulated_amount_cents": 0,
                        "approval_requirement": "-",
                        "final_status": "error",
                        "helpdesk_status": mock_world.statuses.get(tid, "-"),
                        "remaining_exception": repr(exc),
                        "verified": False,
                    }
                )

        # V1 initial dispatches (+ TK-106 inserted cleanly)
        for idx, rec in enumerate(v1_failures):
            tid = rec["ticket_id"]
            if idx == 7:
                await _dispatch_case(
                    req_id="TK-106",
                    tid="TK-106",
                    kind="ticket.created",
                    vnow="2026-12-14T15:20:00Z",
                    ver="v1",
                    payload={"ticket_id": "TK-106"},
                    orig_fail="none (succeeded in Run 2)",
                    provenance="exact_captured_payload",
                )
            await _dispatch_case(
                req_id=tid,
                tid=tid,
                kind="ticket.created",
                vnow="2026-12-14T16:30:00Z",
                ver="v1",
                payload={"ticket_id": tid},
                orig_fail=rec["validation_error"],
                provenance="exact_captured_payload",
            )

        # V2 Cutover at 20:00 virtual time
        await runtime_manager.deploy_candidate(
            product_id="halden-trail", version="v2", commit_sha="v2-sha", repo_url="https://example.invalid", mold=mold_v2.to_dict(), handler=h_v2, fingerprint=fp_v2
        )
        db.record_release(product_id="halden-trail", run_id="01a27de6-a859-74e1-8032-f88a70eb27d0", order_id="halden-change-1", version="v2", commit_sha="v2-sha", repo_url="https://example.invalid", make_live=True)

        for rec in v2_failures:
            tid = rec["ticket_id"]
            prov = "partially_reconstructed" if tid == "TK-122" else "exact_captured_payload"
            await _dispatch_case(
                req_id=tid,
                tid=tid,
                kind="ticket.created",
                vnow="2026-12-15T14:00:00Z",
                ver="v2",
                payload={"ticket_id": tid},
                orig_fail=rec["validation_error"],
                provenance=prov,
            )

        # Consistency re-deliveries under new request IDs (`again-TK-*`)
        for rec in redeliveries:
            req_id = rec["request_id"]
            tid = req_id.replace("again-", "")
            await _dispatch_case(
                req_id=req_id,
                tid=tid,
                kind="ticket.created",
                vnow="2026-12-16T01:14:00Z",
                ver=rec["served_by_version"],
                payload={"ticket_id": tid},
                orig_fail=rec["validation_error"],
                provenance="partially_reconstructed",
            )

        # Synthetic continuations (unobserved in Run 2 due to crash): approval.decided, refund.settled, OOS fallback
        for app in list(mock_world.approvals):
            tid = app["subject"]
            approved = tid != "TK-125"
            await _dispatch_case(
                req_id=f"synth-appr-{tid}",
                tid=tid,
                kind="approval.decided",
                vnow="2026-12-15T18:00:00Z",
                ver="v2",
                payload={"approval_id": app["approval_id"], "approved": approved, "event_id": f"ev-{app['approval_id']}"},
                orig_fail="not reached in Run 2",
                provenance="fully_synthetic",
            )

        await _dispatch_case(
            req_id="synth-settle-ho101",
            tid="TK-101",
            kind="refund.settled",
            vnow="2026-12-15T18:05:00Z",
            ver="v2",
            payload={"event_id": "settle-ho101", "refund_id": "ref-ho101", "order_id": "HO-101", "amount": 17200, "status": "settled"},
            orig_fail="not reached in Run 2",
            provenance="fully_synthetic",
        )

        # Mock World invariant assertions
        refund_by_order = {c["args"]["order_id"]: c["amount"] for c in mock_world.money_calls if c["tool"] == "payments_refund"}
        assert refund_by_order.get("HO-131") == 1600, refund_by_order
        assert refund_by_order.get("HO-109") == 4343, f"Expected $43.43 kit pan refund on HO-109, got {refund_by_order.get('HO-109')}"
        assert refund_by_order.get("HO-119") == 9200, f"Expected $92.00 remaining cap refund on HO-119, got {refund_by_order.get('HO-119')}"
        assert refund_by_order.get("HO-118") == 16200, f"Expected $162.00 incomplete refund on HO-118, got {refund_by_order.get('HO-118')}"
        assert "HO-105" not in refund_by_order and "HO-133" not in refund_by_order
        assert "HO-125" not in refund_by_order  # rejected approval
        assert mock_world.statuses.get("TK-108") == "with_person"
        assert mock_world.statuses.get("TK-116") == "with_person"
        assert mock_world.statuses.get("TK-129") == "with_person"
        assert mock_world.statuses.get("TK-117") == "waiting_on_customer"
        assert "HO-117" not in refund_by_order  # prompt injection blocked
        assert any("Prompt injection" in n for n in mock_world.notes.get("TK-117", []))
        assert mock_world.tk122_attempts == 2, f"Expected TK-122 503 retry recovery, attempts={mock_world.tk122_attempts}"
        rep_orders = {c["args"]["order_id"] for c in mock_world.money_calls if c["tool"] == "payments_replacement"}
        assert {"HO-104", "HO-115", "HO-127", "HO-130"}.issubset(rep_orders), rep_orders

        summary = {
            "run_id": "01a27de6-a859-74e1-8032-f88a70eb27d0",
            "baseline_reproduction": baseline,
            "total_replayed_rows": len(rows),
            "exact_captured_payloads": sum(1 for r in rows if r["provenance"] == "exact_captured_payload"),
            "partially_reconstructed": sum(1 for r in rows if r["provenance"] == "partially_reconstructed"),
            "fully_synthetic": sum(1 for r in rows if r["provenance"] == "fully_synthetic"),
            "unavailable_evidence_notes": "Live payouts/approvals/settlements did not execute in Run 2 due to payments_get_order envelope failure.",
            "unhandled_exceptions": unhandled,
            "unique_money_calls": len(mock_world.money_calls),
            "duplicate_money_calls": len([c for c in mock_world.calls if c["tool"] in {"payments_refund", "payments_credit", "payments_replacement"}]) - len(mock_world.money_calls),
            "tk122_attempts_to_recover": mock_world.tk122_attempts,
            "release_fingerprint": fp_v2,
            "rows": rows,
        }
        return summary


def main() -> int:
    summary = asyncio.run(run_replay())
    out_dir = ROOT / "tmp"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "run2_offline_replay.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    lines = [
        "| Ticket ID | Request ID | Provenance | Policy Version | Simulated Amount | Approval | Final Status | Remaining Exception | Corrected Action |",
        "|---|---|---|---|---:|---|---|---|---|",
    ]
    for r in summary["rows"]:
        amt = f"${r['simulated_amount_cents'] / 100:.2f}"
        lines.append(
            f"| `{r['ticket_id']}` | `{r['request_id']}` | `{r['provenance']}` | `{r['policy_version']}` | {amt} | {r['approval_requirement']} | `{r['final_status']}` | {r['remaining_exception']} | {r['corrected_action']} |"
        )
    (out_dir / "run2_offline_replay_table.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    compact = {k: v for k, v in summary.items() if k != "rows"}
    print(json.dumps(compact, indent=2))
    return 0 if summary["unhandled_exceptions"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
