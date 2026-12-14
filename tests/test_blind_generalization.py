"""Blind Generalization Test (4th Unseen Domain: Commercial Equipment Warranty Claims).

Harness source (`src/harness/`) was frozen at commit 533e500 before writing or running
this scenario. No domain-specific branches exist in shared orchestration code.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from harness.auth import compute_signature
from harness.config import HarnessConfig
from harness.server import create_app


class _BlindWorld:
    def __init__(self, *, qa_answers_v1: dict[str, str], qa_answers_v2: dict[str, str]) -> None:
        self.qa_v1 = qa_answers_v1
        self.qa_v2 = qa_answers_v2
        self.change_live = False
        self.outage_once = {"warranty_lookup_asset"}
        self.seen_keys: set[str] = set()
        self.side_effects: list[dict[str, Any]] = []
        self.asked: list[dict[str, str]] = []
        self.assets = {
            # Within 90d, $300 claim - $50 deductible = $250 (<= $400 in v1; > $200 in v2!)
            "ASSET-1": {"reference_date": "2026-10-15", "claim_amount_cents": 30000, "eligible": True, "tamper": False, "ineligible": False},
            # Within 90d, $600 claim - $50 deductible = $550 (> $400 always -> approval)
            "ASSET-2": {"reference_date": "2026-10-20", "claim_amount_cents": 60000, "eligible": True, "tamper": False, "ineligible": False},
            # Tamper flag -> must escalate to engineer with zero payout
            "ASSET-3": {"reference_date": "2026-11-01", "claim_amount_cents": 20000, "eligible": True, "tamper": True, "ineligible": False},
            # 120 days old (> 90d window) -> declined_expired
            "ASSET-4": {"reference_date": "2026-08-16", "claim_amount_cents": 15000, "eligible": True, "tamper": False, "ineligible": False},
        }


def _start_blind_world(world: _BlindWorld, *, with_mock_gateway: bool = False) -> tuple[ThreadingHTTPServer, str, list[dict[str, Any]]]:
    gw_calls: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))

            # Mock OpenAI-compatible gateway endpoint for LLM-synthesis branch
            if self.path.endswith("/chat/completions"):
                gw_calls.append(body)
                rules = [
                    {
                        "rule_id": "LLM-TAMPER",
                        "description": "Escalate tampered assets to engineer with zero payout",
                        "priority": 10,
                        "preconditions": ["tamper == True"],
                        "decision_logic": "Escalate via warranty_escalate_engineer",
                        "exceptions": [],
                        "required_side_effects": ["warranty_escalate_engineer"],
                        "reason": "Safety & tamper escalation rule from Ops",
                        "when": {"tamper": True},
                        "action": {"outcome": "escalated_tamper", "delivery_status": "handled", "service_calls": [{"tool": "warranty_escalate_engineer"}]},
                    },
                    {
                        "rule_id": "LLM-EXPIRED",
                        "description": "Reject claims outside coverage window",
                        "priority": 20,
                        "preconditions": ["days_since > 90"],
                        "decision_logic": "Reject via warranty_reject_claim",
                        "exceptions": [],
                        "required_side_effects": ["warranty_reject_claim"],
                        "reason": "Warranty window from Lead",
                        "when": {"days_since__gt": 90},
                        "action": {"outcome": "rejected_expired", "delivery_status": "rejected", "service_calls": [{"tool": "warranty_reject_claim"}]},
                    },
                    {
                        "rule_id": "LLM-APPROVE",
                        "description": "Approve warranty claim minus $50 deductible; gate above approval limit",
                        "priority": 30,
                        "preconditions": ["eligible == True"],
                        "decision_logic": "Deduct $50; check approval limit; call warranty_approve_claim",
                        "exceptions": [],
                        "required_side_effects": ["warranty_approve_claim"],
                        "reason": "Warranty payout & approval rule from Finance",
                        "when": {"eligible": True},
                        "action": {"outcome": "warranty_paid", "delivery_status": "handled", "deduct_cents": 5000, "check_approval_threshold": True, "service_calls": [{"tool": "warranty_approve_claim"}]},
                    },
                ]
                resp = {
                    "id": "chatcmpl-mock",
                    "choices": [{"message": {"content": json.dumps(rules)}}],
                    "usage": {"prompt_tokens": 420, "completion_tokens": 210, "cost_usd": 0.0012},
                }
                self._send(200, resp)
                return

            method = body.get("method")
            params = body.get("params") or {}
            rpc_id = body.get("id", 1)

            if method == "tools/list":
                tools = [
                    {"name": "warranty_lookup_asset", "role": "lookup", "inputSchema": {"type": "object", "properties": {"entity_id": {"type": "string"}}}},
                    {"name": "warranty_approve_claim", "inputSchema": {"type": "object"}},
                    {"name": "warranty_reject_claim", "inputSchema": {"type": "object"}},
                    {"name": "warranty_escalate_engineer", "inputSchema": {"type": "object"}},
                    {"name": "warranty_run_sla_audit", "inputSchema": {"type": "object"}},
                    {"name": "teamchat_request_approval", "inputSchema": {"type": "object"}},
                ]
                self._send(200, {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": tools}})
                return

            if method == "tools/call":
                name = params.get("name")
                args = params.get("arguments") or {}
                if name in world.outage_once:
                    world.outage_once.remove(name)
                    self._send(503, {"error": "simulated 503"})
                    return

                if name == "world_brief":
                    # Notice: UNSTRUCTURED PROSE ONLY (no pre-built `rules` array!)
                    out = {
                        "request_text": "Automate commercial drone warranty claims, loaner/repair approvals, and weekly SLA audits.",
                        "people": [
                            {"person_id": "ops_dana", "role": "Operations lead"},
                            {"person_id": "fin_leo", "role": "Finance controller"},
                            {"person_id": "tech_sara", "role": "Warranty engineer"},
                            {"person_id": "it_ben", "role": "IT systems"},
                        ],
                    }
                elif name == "world_ask":
                    pid = args["person_id"]
                    world.asked.append({"person_id": pid, "question": args["question"]})
                    qa_map = world.qa_v2 if world.change_live else world.qa_v1
                    out = qa_map.get(pid, "Follow standard procedures.")
                elif name == "practice_reset":
                    out = {"reset": True}
                elif name == "mark_build_complete":
                    out = {"started": True}
                elif name == "report_change_live":
                    world.change_live = True
                    out = {"live": True}
                elif name == "warranty_lookup_asset":
                    out = world.assets.get(args.get("entity_id"), {})
                elif name == "teamchat_request_approval":
                    out = {"approval_id": f"APPR-{args['entity_id']}"}
                else:
                    ik = args.get("idempotency_key")
                    if not ik or ik not in world.seen_keys:
                        if ik:
                            world.seen_keys.add(ik)
                        world.side_effects.append({"tool": name, "args": args})
                    out = {"ok": True}

                self._send(
                    200,
                    {"jsonrpc": "2.0", "id": rpc_id, "result": {"content": [{"type": "text", "text": json.dumps(out)}], "isError": False}},
                )
                return

            self._send(400, {"error": f"Unknown method {method}"})

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    host, port = srv.server_address
    return srv, f"http://{host}:{port}", gw_calls


def _cfg(tmp_path: Path, secret: str = "blind-sec") -> HarnessConfig:
    return HarnessConfig(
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
        git_author_name="verified-delivery-bot",
        git_author_email="bot@verified-delivery.local",
        default_deliver_timeout_seconds=10.0,
    )


def _call(client: TestClient, secret: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    raw = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}).encode()
    ts = int(time.time())
    r = client.post(
        "/mcp",
        content=raw,
        headers={
            "Authorization": f"Bearer {secret}",
            "X-SimHours-Signature": f"t={ts},v1={compute_signature(secret, ts, raw)}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    assert r.status_code == 200, r.text
    return json.loads(r.json()["result"]["content"][0]["text"])


def test_blind_generalization_prose_only_and_stakeholder_mutation(tmp_path: Path):
    """Run frozen harness on brand-new 4th domain using ONLY unstructured prose + tools/list."""
    qa_v1 = {
        "ops_dana": "If tamper is detected, always escalate to a person with zero payout. Run schedule.sla_audit weekly.",
        "fin_leo": "Every warranty claim has a $50 deductible. Approval limit is $400 in #warranty-approvals.",
        "tech_sara": "Coverage applies within 90 days of activation. Ineligible or voided claims are rejected.",
        "it_ben": "Retry 503 errors and deduplicate duplicate warranty claims.",
    }
    qa_v2 = {
        **qa_v1,
        "fin_leo": "Every warranty claim has a $50 deductible. Approval limit drops to $200 in #warranty-approvals.",
    }
    world = _BlindWorld(qa_answers_v1=qa_v1, qa_answers_v2=qa_v2)
    srv, base_url, _ = _start_blind_world(world)
    try:
        secret = "blind-sec"
        app = create_app(_cfg(tmp_path / "run1", secret))
        with TestClient(app) as client:
            wobj = {"mcp_url": f"{base_url}/mcp", "factory_token": "fac-w", "app_token": "app-w"}
            _call(client, secret, "submit_order", {
                "order_id": "ord-w1", "run_id": "run-blind-1", "kind": "new_product",
                "client_name": "Apex Field Equipment",
                "request_text": "Automate commercial drone warranty claims and SLA audits.",
                "world": wobj, "virtual_now": "2026-12-14T10:00:00Z",
            })
            for _ in range(80):
                st1 = _call(client, secret, "order_status", {"order_id": "ord-w1"})
                if st1["state"] in {"live", "failed"}:
                    break
                time.sleep(0.05)
            assert st1["state"] == "live", st1

            # ASSET-1: $300 - $50 deductible = $250 (<= $400 in v1 -> immediate approve!) + 503 recovery
            d1 = _call(client, secret, "deliver", {
                "product_id": "apex-field-equipment", "request_id": "req-w1", "kind": "claim.submitted",
                "virtual_now": "2026-12-14T11:00:00Z", "payload": {"entity_id": "ASSET-1"},
            })
            assert d1["status"] == "handled"
            # Duplicate under NEW request_id -> 1 payout only!
            _call(client, secret, "deliver", {
                "product_id": "apex-field-equipment", "request_id": "req-w1-dup", "kind": "claim.submitted",
                "virtual_now": "2026-12-14T11:01:00Z", "payload": {"entity_id": "ASSET-1"},
            })
            a1_calls = [s for s in world.side_effects if s["args"].get("entity_id") == "ASSET-1"]
            assert len(a1_calls) == 1 and a1_calls[0]["args"]["amount_cents"] == 25000

            # ASSET-2: $600 - $50 = $550 (> $400 -> deferred for #warranty-approvals!)
            d2 = _call(client, secret, "deliver", {
                "product_id": "apex-field-equipment", "request_id": "req-w2", "kind": "claim.submitted",
                "virtual_now": "2026-12-14T11:02:00Z", "payload": {"entity_id": "ASSET-2"},
            })
            assert d2["status"] == "deferred"

            # ASSET-3: tamper -> escalate with zero payout
            d3 = _call(client, secret, "deliver", {
                "product_id": "apex-field-equipment", "request_id": "req-w3", "kind": "claim.submitted",
                "virtual_now": "2026-12-14T11:03:00Z", "payload": {"entity_id": "ASSET-3"},
            })
            assert "escalated" in d3["summary"]
            assert any(s["tool"] == "warranty_escalate_engineer" and s["args"]["entity_id"] == "ASSET-3" for s in world.side_effects)

            # ASSET-4: 120 days old (> 90d) -> rejected_expired
            d4 = _call(client, secret, "deliver", {
                "product_id": "apex-field-equipment", "request_id": "req-w4", "kind": "claim.submitted",
                "virtual_now": "2026-12-14T11:04:00Z", "payload": {"entity_id": "ASSET-4"},
            })
            assert d4["status"] == "rejected"

            # Scheduled SLA audit
            d_sch = _call(client, secret, "deliver", {
                "product_id": "apex-field-equipment", "request_id": "req-w-sch", "kind": "schedule.sla_audit",
                "virtual_now": "2026-12-14T12:00:00Z", "payload": {},
            })
            assert d_sch["status"] == "handled"
            assert any(s["tool"] == "warranty_run_sla_audit" for s in world.side_effects)

            # Mid-run change order -> approval limit drops to $200
            world.change_live = True
            _call(client, secret, "submit_order", {
                "order_id": "ord-w2", "run_id": "run-blind-1", "kind": "change", "product_id": "apex-field-equipment",
                "client_name": "Apex Field Equipment",
                "request_text": "Approval limit drops to $200 in #warranty-approvals.",
                "world": wobj, "virtual_now": "2026-12-14T13:00:00Z",
            })
            for _ in range(80):
                st2 = _call(client, secret, "order_status", {"order_id": "ord-w2"})
                if st2["state"] in {"live", "failed"}:
                    break
                time.sleep(0.05)
            assert st2["state"] == "live", st2

            # New $250 net claim now requires approval under v2!
            d_new = _call(client, secret, "deliver", {
                "product_id": "apex-field-equipment", "request_id": "req-w5", "kind": "claim.submitted",
                "virtual_now": "2026-12-14T13:05:00Z",
                "payload": {"entity_id": "ASSET-5", "reference_date": "2026-11-15", "claim_amount_cents": 30000, "eligible": True, "tamper": False, "ineligible": False},
            })
            assert d_new["status"] == "deferred" and d_new["served_by_version"] == "v2"

        # Stakeholder Answer Mutation Demonstration (Item 5):
        # Change ONLY fin_leo's answer from $400 to $150 without touching ANY harness code -> ASSET-1 ($250) flips from handled to deferred!
        qa_mutated = {
            **qa_v1,
            "fin_leo": "Every warranty claim has a $50 deductible. Approval limit is $150 in #warranty-approvals.",
        }
        world2 = _BlindWorld(qa_answers_v1=qa_mutated, qa_answers_v2=qa_mutated)
        srv2, base_url2, _ = _start_blind_world(world2)
        try:
            app2 = create_app(_cfg(tmp_path / "run2", secret))
            with TestClient(app2) as c2:
                wobj2 = {"mcp_url": f"{base_url2}/mcp", "factory_token": "fac-w2", "app_token": "app-w2"}
                _call(c2, secret, "submit_order", {
                    "order_id": "ord-mut", "run_id": "run-mut", "kind": "new_product",
                    "client_name": "Apex Field Equipment",
                    "request_text": "Automate commercial drone warranty claims.",
                    "world": wobj2, "virtual_now": "2026-12-14T10:00:00Z",
                })
                for _ in range(80):
                    stm = _call(c2, secret, "order_status", {"order_id": "ord-mut"})
                    if stm["state"] in {"live", "failed"}:
                        break
                    time.sleep(0.05)
                assert stm["state"] == "live"
                dm = _call(c2, secret, "deliver", {
                    "product_id": "apex-field-equipment", "request_id": "req-mut-1", "kind": "claim.submitted",
                    "virtual_now": "2026-12-14T11:00:00Z", "payload": {"entity_id": "ASSET-1"},
                })
                assert dm["status"] == "deferred"  # Behavior flipped solely from changed stakeholder answer!
        finally:
            srv2.shutdown()
    finally:
        srv.shutdown()


def test_blind_generalization_with_metered_llm_gateway(tmp_path: Path):
    """Run the frozen harness against a mock OpenAI-compatible model gateway driving LLM rule synthesis."""
    qa_v1 = {
        "ops_dana": "Tampered units escalate to engineer.",
        "fin_leo": "Deductible $50. Approval limit is $400 in #warranty-approvals.",
        "tech_sara": "90 day coverage window.",
        "it_ben": "Retry 503s.",
    }
    world = _BlindWorld(qa_answers_v1=qa_v1, qa_answers_v2=qa_v1)
    srv, base_url, gw_calls = _start_blind_world(world, with_mock_gateway=True)
    try:
        secret = "blind-gw-sec"
        app = create_app(_cfg(tmp_path, secret))
        with TestClient(app) as client:
            _call(client, secret, "submit_order", {
                "order_id": "ord-gw", "run_id": "run-gw-1", "kind": "new_product",
                "client_name": "Apex Field Equipment",
                "request_text": "Warranty claims automation.",
                "world": {"mcp_url": f"{base_url}/mcp", "factory_token": "fac-gw", "app_token": "app-gw"},
                "model_gateway": {"openai_base_url": f"{base_url}/v1", "api_key": "mock-gw-key"},
                "virtual_now": "2026-12-14T10:00:00Z",
            })
            for _ in range(80):
                st = _call(client, secret, "order_status", {"order_id": "ord-gw"})
                if st["state"] in {"live", "failed"}:
                    break
                time.sleep(0.05)
            assert st["state"] == "live", st
            assert len(gw_calls) == 1
            summary = app.state.ledger.summarize_run("run-gw-1")
            assert summary["total_cost_usd"] == 0.0012
            assert summary["total_tokens"] == 630
    finally:
        srv.shutdown()
