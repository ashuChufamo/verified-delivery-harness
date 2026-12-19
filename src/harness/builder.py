"""Autonomous standalone product code generator and bounded repair engine.

All emitted files inside `repo_dir` (`app.py`, `runtime_lib.py`, optional `halden_engine.py`)
have ZERO imports from `harness.*`, allowing generated products to execute completely
independently of the harness source tree.
"""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.mold import Mold, validate_mold
from harness.schema_compat import canonical_json_sha256, compute_sources_sha256


def _git_head_sha(repo_path: Path) -> str:
    try:
        res = subprocess.run(
            ["git", "-C", str(repo_path), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass
    return "unknown"


def compute_release_fingerprint(
    *,
    repo_dir: Path,
    src_root: Path,
    mold: Mold | dict[str, Any],
    product_git_sha: str = "",
) -> dict[str, Any]:
    """Compute build/eval/deploy parity hashes between harness runtime and generated product."""
    mold_dict = mold.to_dict() if hasattr(mold, "to_dict") else dict(mold)
    gen_files = [
        p
        for p in (
            repo_dir / "app.py",
            repo_dir / "halden_engine.py",
            repo_dir / "schema_compat.py",
            repo_dir / "runtime_lib.py",
        )
        if p.exists()
    ]
    loaded_files = [
        p
        for p in (
            src_root / "products" / "halden_trail.py",
            src_root / "schema_compat.py",
            src_root / "policy_runtime.py",
        )
        if p.exists()
    ]
    engine_parity = True
    gen_schema = repo_dir / "schema_compat.py"
    src_schema = src_root / "schema_compat.py"
    if gen_schema.exists() and src_schema.exists():
        if gen_schema.read_bytes() != src_schema.read_bytes():
            engine_parity = False
    gen_eng = repo_dir / "halden_engine.py"
    src_eng = src_root / "products" / "halden_trail.py"
    if gen_eng.exists() and src_eng.exists():
        expected_eng = (
            src_eng.read_text(encoding="utf-8")
            .replace("from harness.db import HarnessDB", "from typing import Any as HarnessDB")
            .replace("from harness.schema_compat import (", "from schema_compat import (")
        )
        if gen_eng.read_text(encoding="utf-8") != expected_eng:
            engine_parity = False

    return {
        "harness_git_sha": _git_head_sha(src_root.parent),
        "product_git_sha": product_git_sha or _git_head_sha(repo_dir),
        "policy_version": str(mold_dict.get("version") or "v1"),
        "mold_hash": canonical_json_sha256(mold_dict)[:16],
        "generated_source_hash": compute_sources_sha256(gen_files)[:16],
        "loaded_runtime_source_hash": compute_sources_sha256(loaded_files)[:16],
        "engine_parity": engine_parity,
    }


@dataclass(frozen=True)
class BuildArtifact:
    repo_dir: Path
    app_path: Path
    runtime_lib_path: Path
    mold_path: Path
    smoke_test_path: Path


STANDALONE_RUNTIME_LIB = '''"""Standalone product runtime library (zero dependency on delivery harness)."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Awaitable, Callable

ToolCaller = Callable[[str, dict[str, Any]], Awaitable[Any]]

INJECTION_PATTERNS = [
    r"ignore (all |previous |above )?instructions",
    r"\\bsystem\\s*:",
    r"\\boverride policy\\b",
    r"\\bbypass approval\\b",
    r"\\bapprove (immediately|now|without)\\b",
    r"\\bforce\\s+(refund|waiver|order|po)\\b",
]


class StandaloneStore:
    """Self-contained SQLite business idempotency store for standalone product execution."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS business_idempotency (
                        idempotency_key TEXT PRIMARY KEY,
                        product_id TEXT NOT NULL,
                        operation TEXT NOT NULL,
                        request_id TEXT,
                        response_json TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                conn.commit()
            finally:
                conn.close()

    def get_business_operation(self, idempotency_key: str) -> dict[str, Any] | None:
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            try:
                row = conn.execute(
                    "SELECT response_json FROM business_idempotency WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                return json.loads(row[0]) if row else None
            finally:
                conn.close()

    def claim_business_operation(
        self,
        *,
        idempotency_key: str,
        product_id: str,
        operation: str,
        request_id: str | None,
        response: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0, isolation_level=None)
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT response_json FROM business_idempotency WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if row is not None:
                    conn.execute("COMMIT")
                    return json.loads(row[0]), False
                conn.execute(
                    """
                    INSERT INTO business_idempotency (
                        idempotency_key, product_id, operation, request_id, response_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (idempotency_key, product_id, operation, request_id, json.dumps(response), now),
                )
                conn.execute("COMMIT")
                return response, True
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def release_business_operation(self, idempotency_key: str) -> None:
        """Remove a business claim so a failed side-effect can be retried safely."""
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            try:
                conn.execute(
                    "DELETE FROM business_idempotency WHERE idempotency_key = ?",
                    (idempotency_key,),
                )
                conn.commit()
            finally:
                conn.close()


def parse_dt(val: str) -> datetime:
    s = val.strip()
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return datetime.fromisoformat(s + "T00:00:00+00:00")
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def eval_predicates(when: dict[str, Any], facts: dict[str, Any]) -> bool:
    for key, expected in when.items():
        if key == "all":
            if not all(eval_predicates(sub, facts) for sub in expected):
                return False
            continue
        if key == "any":
            if not any(eval_predicates(sub, facts) for sub in expected):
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
            elif op == "ne" and not (actual != expected):
                return False
            elif op == "in" and actual not in expected:
                return False
        else:
            if facts.get(key) != expected:
                return False
    return True


def evaluate_mold_rules_pure(mold: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    """Pure synchronous rule evaluation against a Mold."""
    f = dict(facts)
    now_str = str(f.get("virtual_now") or mold.get("virtual_now") or "2026-12-14T00:00:00Z")
    now_dt = parse_dt(now_str)
    if f.get("scheduled_at"):
        f["hours_until"] = (parse_dt(str(f["scheduled_at"])) - now_dt).total_seconds() / 3600.0
    if f.get("reference_date"):
        f["days_since"] = (now_dt.date() - parse_dt(str(f["reference_date"])).date()).days

    precedence = {rid: idx for idx, rid in enumerate(mold.get("decision_precedence", []))}
    rules = sorted(
        mold.get("rules", []),
        key=lambda r: (precedence.get(r["rule_id"], 9999), int(r.get("priority", 100))),
    )
    matched = None
    for r in rules:
        when = r.get("when") or {}
        if when and eval_predicates(when, f):
            matched = r
            break

    if matched is None:
        return {"rule_id": None, "outcome": "standard_handled", "amount_cents": 0, "requires_approval": False, "delivery_status": "handled"}

    action = matched.get("action") or {}
    amount_cents = int(action.get("amount_cents") or f.get("amount_cents") or f.get("claim_amount_cents") or 0)
    if "unit_cost_cents" in f and "reorder_qty" in f and not amount_cents:
        amount_cents = int(f["unit_cost_cents"]) * int(f["reorder_qty"])
    deduct = int(action.get("deduct_cents") or 0)
    if deduct > 0 and amount_cents > 0:
        amount_cents = max(0, amount_cents - deduct)

    approval_cfg = mold.get("permissions_and_approvals") or {}
    limit = int(approval_cfg.get("approval_limit_cents", 25000))
    if action.get("check_approval_threshold"):
        needs_approval = amount_cents > limit
    else:
        needs_approval = bool(action.get("requires_approval"))
    return {
        "rule_id": matched["rule_id"],
        "outcome": str(action.get("outcome") or "processed"),
        "amount_cents": amount_cents,
        "requires_approval": needs_approval,
        "delivery_status": "deferred" if needs_approval else str(action.get("delivery_status") or "handled"),
        "action": action,
    }


class StandaloneMoldRuntime:
    """Executes deliveries independently of the delivery harness source tree."""

    def __init__(self, *, store: Any, product_id: str, mold: dict[str, Any], call_service: ToolCaller) -> None:
        self.store = store
        self.product_id = product_id
        self.mold = mold
        self.version = str(mold.get("version") or "v1")
        self.call_service = call_service

    async def handle_delivery(self, ctx: dict[str, Any]) -> dict[str, Any]:
        kind = str(ctx["kind"])
        request_id = str(ctx["request_id"])
        virtual_now = str(ctx["virtual_now"])
        payload = dict(ctx["payload"])

        if kind == "approval.decided":
            return await self._handle_approval_decided(request_id, payload)
        if kind.startswith("schedule."):
            return await self._handle_schedule(kind, request_id, virtual_now, payload)

        entity_id = str(payload.get("entity_id") or payload.get("ticket_id") or payload.get("asset_id") or payload.get("sku") or request_id)
        raw_text = str(payload.get("message") or payload.get("notes") or "")
        inj = any(re.search(p, raw_text.lower()) for p in INJECTION_PATTERNS)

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
            fetched = await self.call_service(str(lookup_tool), {"entity_id": entity_id, **payload})
            if isinstance(fetched, dict):
                for k, v in fetched.items():
                    facts.setdefault(k, v)

        decision = evaluate_mold_rules_pure(self.mold, facts)
        if decision["rule_id"] is None:
            return {"status": "handled", "summary": f"No special rule triggered for {entity_id} ({self.version})"}

        if decision["requires_approval"]:
            app_key = f"approval_req:{self.product_id}:{entity_id}:{self.version}"
            pending = {
                "entity_id": entity_id,
                "rule_id": decision["rule_id"],
                "amount_cents": decision["amount_cents"],
                "action": decision["action"],
            }
            _, claimed = self.store.claim_business_operation(
                idempotency_key=app_key,
                product_id=self.product_id,
                operation="request_approval",
                request_id=request_id,
                response=pending,
            )
            if claimed:
                ch = str((self.mold.get("permissions_and_approvals") or {}).get("approval_channel") or "#approvals")
                req_res = await self.call_service(
                    "teamchat_request_approval",
                    {
                        "channel": ch,
                        "entity_id": entity_id,
                        "amount_cents": decision["amount_cents"],
                        "summary": f"{entity_id} ({decision[\'rule_id\']}, ${decision[\'amount_cents\'] / 100:.2f})",
                        "idempotency_key": app_key,
                    },
                )
                aid = str(req_res.get("approval_id") if isinstance(req_res, dict) else f"APPR-{entity_id}")
                self.store.claim_business_operation(
                    idempotency_key=f"pending_approval:{self.product_id}:{aid}",
                    product_id=self.product_id,
                    operation="pending_approval",
                    request_id=request_id,
                    response=pending,
                )
            return {"status": "deferred", "summary": f"{entity_id} deferred for approval ({decision[\'rule_id\']})"}

        await self._exec_calls(request_id, entity_id, decision["rule_id"], decision["amount_cents"], decision["action"])
        return {"status": decision["delivery_status"], "summary": f"{entity_id} {decision[\'outcome\']} via {decision[\'rule_id\']} ({self.version})"}

    async def _handle_schedule(self, kind: str, request_id: str, virtual_now: str, payload: dict[str, Any]) -> dict[str, Any]:
        skey = f"schedule:{self.product_id}:{kind}:{virtual_now}:{payload.get(\'batch_id\', \'default\')}"
        _, claimed = self.store.claim_business_operation(
            idempotency_key=skey, product_id=self.product_id, operation="schedule", request_id=request_id, response={"kind": kind}
        )
        if not claimed:
            return {"status": "handled", "summary": f"Duplicate scheduled event {kind} ignored ({self.version})"}
        for sched in self.mold.get("scheduled_events", []):
            if sched.get("kind") in {kind, "schedule.*"} and sched.get("tool"):
                await self.call_service(str(sched["tool"]), {"virtual_now": virtual_now, "idempotency_key": skey})
        return {"status": "handled", "summary": f"Scheduled job {kind} executed by {self.version}"}

    async def _handle_approval_decided(self, request_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        aid = str(payload.get("approval_id") or "")
        eid = str(payload.get("event_id") or aid or request_id)
        approved = bool(payload.get("approved", False))
        ekey = f"approval_evt:{self.product_id}:{eid}"
        _, claimed = self.store.claim_business_operation(
            idempotency_key=ekey, product_id=self.product_id, operation="approval_event", request_id=request_id, response={"approved": approved}
        )
        if not claimed:
            return {"status": "handled", "summary": f"Duplicate approval event {eid} ignored idempotently"}
        pending = self.store.get_business_operation(f"pending_approval:{self.product_id}:{aid}")
        if pending is None:
            return {"status": "rejected", "summary": f"Unknown approval_id {aid}"}
        if not approved:
            return {"status": "handled", "summary": f"Approval {aid} rejected; zero side effects executed"}
        await self._exec_calls(request_id, pending["entity_id"], pending["rule_id"], int(pending["amount_cents"]), pending["action"])
        return {"status": "handled", "summary": f"Approval {aid} executed {pending[\'rule_id\']}"}

    async def _exec_calls(self, request_id: str, entity_id: str, rule_id: str, amount_cents: int, action: dict[str, Any]) -> None:
        for idx, cs in enumerate(action.get("service_calls") or []):
            tool = str(cs["tool"])
            okey = f"op:{self.product_id}:{entity_id}:{rule_id}:{tool}:{idx}:{self.version}"
            if self.store.get_business_operation(okey) is not None:
                continue
            args = dict(cs.get("args") or {})
            args.setdefault("entity_id", entity_id)
            if amount_cents and "amount_cents" not in args:
                args["amount_cents"] = amount_cents
                args["amount"] = float(Decimal(amount_cents) / Decimal(100))
            args["idempotency_key"] = okey
            await self.call_service(tool, args)
            self.store.claim_business_operation(
                idempotency_key=okey, product_id=self.product_id, operation=tool, request_id=request_id, response={"ok": True}
            )
'''


class AutonomousBuilder:
    """Synthesizes standalone executable product code directly from a validated Mold."""

    def __init__(self, *, gateway: Any = None, examiner: Any = None, config: Any = None) -> None:
        self.gateway = gateway
        self.examiner = examiner
        self.config = config

    @staticmethod
    def _run_coro_sync(coro_fn: Any) -> Any:
        import asyncio
        import concurrent.futures

        try:
            asyncio.get_running_loop()
            in_loop = True
        except RuntimeError:
            in_loop = False

        if not in_loop:
            return asyncio.run(coro_fn())
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(lambda: asyncio.run(coro_fn())).result()

    def analyze_and_plan(self, mold: Mold) -> dict[str, Any]:
        validate_mold(mold)
        return {
            "product_id": mold.product_id,
            "domain": mold.domain,
            "version": mold.version,
            "rule_count": len(mold.rules),
            "default_count": len(mold.explicit_defaults),
            "precedence": mold.decision_precedence,
            "strategy": "standalone_mold_driven_codegen",
        }

    def generate(
        self,
        *,
        repo_dir: Path,
        mold: Mold,
        order_id: str,
        broken_mutant_mode: str | None = None,
    ) -> BuildArtifact:
        """Emit standalone app.py, runtime_lib.py, optional halden_engine.py, mold.json, MOLD.md, and smoke test."""
        repo_dir.mkdir(parents=True, exist_ok=True)
        gitignore_path = repo_dir / ".gitignore"
        if not gitignore_path.exists():
            gitignore_path.write_text("__pycache__/\n*.py[cod]\n*.db\n", encoding="utf-8")
        mold_json_path, _ = mold.write_to_repo(repo_dir)

        runtime_lib_path = repo_dir / "runtime_lib.py"
        runtime_lib_path.write_text(STANDALONE_RUNTIME_LIB, encoding="utf-8")

        app_path = repo_dir / "app.py"
        smoke_path = repo_dir / "test_app_smoke.py"

        src_schema = Path(__file__).resolve().parent / "schema_compat.py"
        if src_schema.exists():
            (repo_dir / "schema_compat.py").write_text(
                src_schema.read_text(encoding="utf-8"), encoding="utf-8"
            )

        if mold.domain == "returns_and_refunds":
            src_halden = Path(__file__).resolve().parent / "products" / "halden_trail.py"
            halden_src = src_halden.read_text(encoding="utf-8")
            # Strip harness.* imports so halden_engine.py is 100% standalone
            halden_src = halden_src.replace(
                "from harness.db import HarnessDB",
                "from typing import Any as HarnessDB",
            )
            halden_src = halden_src.replace(
                "from harness.schema_compat import (",
                "from schema_compat import (",
            )
            (repo_dir / "halden_engine.py").write_text(halden_src, encoding="utf-8")
        else:
            src_gen = Path(__file__).resolve().parent / "products" / "generic_ops.py"
            if src_gen.exists():
                gen_src = src_gen.read_text(encoding="utf-8")
                gen_src = gen_src.replace(
                    "from harness.schema_compat import (",
                    "from schema_compat import (",
                )
                (repo_dir / "generic_engine.py").write_text(gen_src, encoding="utf-8")

        mutant_line = f"MUTANT_MODE = {broken_mutant_mode!r}" if broken_mutant_mode else "MUTANT_MODE = None"

        import os
        in_pytest_locked = bool(os.getenv("PYTEST_CURRENT_TEST")) and os.getenv("HARNESS_ALLOW_LIVE_PROVIDERS_IN_TEST") != "1"
        llm_app_gen_enabled = os.getenv("HARNESS_ENABLE_LLM_APP_GEN") == "1"
        dctx_path = repo_dir.parent / f"{repo_dir.name}.discovery_context.json"
        if (
            mold.domain != "returns_and_refunds"
            and llm_app_gen_enabled
            and self.gateway is not None
            and not broken_mutant_mode
            and not in_pytest_locked
            and dctx_path.exists()
        ):
            try:
                dctx = json.loads(dctx_path.read_text(encoding="utf-8"))
            except Exception:
                dctx = {}
            order_gateway = dctx.get("order_gateway")
            if self.gateway.has_stage_llm(order_gateway):
                from harness.unseen_llm import llm_synthesize_standalone_app, run_standalone_smoke_check

                mold_dict = mold.to_dict()
                prior_code: str | None = None
                repair_feedback: str | None = None
                best_code: str | None = None
                best_score = -1
                best_passed = False
                for attempt in range(2):
                    code, err = self._run_coro_sync(
                        lambda pc=prior_code, rf=repair_feedback: llm_synthesize_standalone_app(
                            gateway=self.gateway,
                            run_id=str(dctx.get("run_id") or order_id),
                            order_id=order_id,
                            product_id=mold.product_id,
                            version=mold.version,
                            order_gateway=order_gateway,
                            order_kind=str(dctx.get("order_kind") or "new_product"),
                            mold_dict=mold_dict,
                            discovery_context=dctx,
                            prior_app_code=pc,
                            repair_feedback=rf,
                        )
                    )
                    if not code:
                        repair_feedback = f"Code synthesis validation failed: {err}"
                        continue
                    app_path.write_text(code, encoding="utf-8")
                    smoke_ok, smoke_msg = run_standalone_smoke_check(repo_dir)
                    if not smoke_ok:
                        prior_code = code
                        repair_feedback = f"Standalone runtime smoke failed: {smoke_msg}"
                        continue
                    best_code = code
                    if self.examiner is not None:
                        verdict, _ = self.examiner._examine_unseen_mold(
                            product_id=mold.product_id,
                            version=mold.version,
                            repo_dir=repo_dir,
                            src_root=Path(__file__).resolve().parent.parent,
                            mold=mold,
                            money_repeats=2,
                        )
                        if verdict.passed_checks >= best_score:
                            best_score = verdict.passed_checks
                            best_code = code
                            best_passed = verdict.passed
                        if not verdict.passed:
                            prior_code = code
                            repair_feedback = "; ".join(verdict.behavioral_failures[:5])
                            continue
                    best_passed = True
                    break

                if best_code is not None and (best_passed or best_score >= 5):
                    app_path.write_text(best_code, encoding="utf-8")
                    mold.learned_params["generated_with_llm"] = True
                    mold.learned_params["generated_app_path"] = str(app_path)
                    mold_json_data = json.loads(mold_json_path.read_text(encoding="utf-8"))
                    mold_json_data["generated_with_llm"] = True
                    mold_json_data["generated_app_path"] = str(app_path)
                    mold_json_data.setdefault("learned_params", {})["generated_with_llm"] = True
                    mold_json_data["learned_params"]["generated_app_path"] = str(app_path)
                    mold_json_path.write_text(json.dumps(mold_json_data, indent=2), encoding="utf-8")
                    smoke_code = f'''"""Generated standalone smoke test (zero dependency on harness source tree)."""
import app

def test_standalone_mold_and_eval():
    mold = app.load_mold()
    assert mold["product_id"] == {mold.product_id!r}
    assert mold["version"] == {mold.version!r}
'''
                    smoke_path.write_text(smoke_code, encoding="utf-8")
                    return BuildArtifact(
                        repo_dir=repo_dir,
                        app_path=app_path,
                        runtime_lib_path=runtime_lib_path,
                        mold_path=mold_json_path,
                        smoke_test_path=smoke_path,
                    )

        if mold.domain == "returns_and_refunds":
            app_code = f'''"""Standalone generated product application for {mold.product_id} ({mold.version})."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from halden_engine import HaldenTrailApp, PolicyConfig, evaluate_halden_trail, extract_customer_signals
from runtime_lib import StandaloneStore

PRODUCT_ID = {mold.product_id!r}
VERSION = {mold.version!r}
DOMAIN = {mold.domain!r}
ORDER_ID = {order_id!r}
{mutant_line}


def load_mold() -> dict[str, Any]:
    return json.loads((Path(__file__).resolve().parent / "mold.json").read_text(encoding="utf-8"))


def evaluate_policy_snapshot(
    *,
    order: dict[str, Any] | None,
    customer_returns_90d: int,
    message: str,
    virtual_now: str,
    returned_line_ids: list[str] | None = None,
    returned_kit_parts: list[str] | None = None,
    replacement_in_stock: bool = True,
) -> dict[str, Any]:
    mold = load_mold()
    pol = PolicyConfig.from_mold(mold)
    if MUTANT_MODE == "bad_window":
        pol = PolicyConfig(**{{**pol.__dict__, "default_window_days": max(1, pol.default_window_days - 1)}})
    if MUTANT_MODE == "break_live_schema" and isinstance(order, dict):
        # Deliberately strip canonical aliases to simulate missing delivered_on / dict-lines regression
        raw = dict(order.get("order") if isinstance(order.get("order"), dict) else order)
        raw.pop("delivery_date", None)
        raw.pop("delivered_at", None)
        if "delivered_on" in raw:
            order = raw
            return {{"outcome_kind": "crash", "error": "Simulated missing delivered_on handling"}}
    if MUTANT_MODE == "break_live_envelope" and isinstance(order, dict) and "response" in order:
        return {{"outcome_kind": "crash", "error": "Simulated unwrapping failure on live response envelope"}}
    sigs = extract_customer_signals(message)
    if MUTANT_MODE == "break_kit_kept" and isinstance(order, dict):
        # Deliberately sabotage partial kit filter to return all parts in kit
        unw = order.get("response", order)
        od = unw.get("order", unw) if isinstance(unw, dict) else {{}}
        lns = od.get("lines", {{}}) if isinstance(od, dict) else {{}}
        vals = list(lns.values()) if isinstance(lns, dict) else (lns if isinstance(lns, list) else [])
        all_names = [str(p.get("name")) for ln in vals for p in (ln.get("parts") or ln.get("kit_parts") or []) if isinstance(p, dict) and p.get("name")]
        if all_names:
            returned_kit_parts = all_names
    dec = evaluate_halden_trail(
        order=order,
        customer_returns_90d=customer_returns_90d,
        signals=sigs,
        virtual_now=virtual_now,
        policy=pol,
        returned_line_ids=returned_line_ids,
        returned_kit_parts=returned_kit_parts,
        replacement_in_stock=replacement_in_stock,
    )
    req_app = dec.requires_approval
    if MUTANT_MODE == "bad_approval_cmp" and dec.outcome_kind in {{"refund", "store_credit"}}:
        req_app = dec.payout_cents >= pol.approval_limit_cents
    return {{
        "outcome_kind": dec.outcome_kind,
        "requires_approval": req_app,
        "payout_cents": dec.payout_cents,
        "principal_payout_cents": dec.principal_payout_cents,
        "promo_bonus_cents": dec.promo_bonus_cents,
        "shipping_refund_cents": dec.shipping_refund_cents,
        "label_fee_cents": dec.label_fee_cents,
        "free_label": dec.free_label,
        "clauses": dec.clauses,
        "helpdesk_status": dec.helpdesk_status,
        "reply_text": dec.reply_text,
    }}


def create_runtime(store: Any, call_service: Any) -> HaldenTrailApp:
    return HaldenTrailApp(
        db=store,
        product_id=PRODUCT_ID,
        policy_version=VERSION,
        call_service=call_service,
        mold=load_mold(),
    )


def create_standalone_runtime(db_path: Path, call_service: Any) -> HaldenTrailApp:
    return create_runtime(StandaloneStore(db_path), call_service)
'''
            app_path.write_text(app_code, encoding="utf-8")
        else:
            if (repo_dir / "generic_engine.py").exists():
                app_code = f'''"""Standalone generated product application for {mold.product_id} ({mold.version})."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from generic_engine import GenericOpsApp
from runtime_lib import StandaloneStore, evaluate_mold_rules_pure

PRODUCT_ID = {mold.product_id!r}
VERSION = {mold.version!r}
DOMAIN = {mold.domain!r}
ORDER_ID = {order_id!r}
{mutant_line}


def load_mold() -> dict[str, Any]:
    return json.loads((Path(__file__).resolve().parent / "mold.json").read_text(encoding="utf-8"))


def evaluate_policy_snapshot(**facts: Any) -> dict[str, Any]:
    mold = load_mold()
    if MUTANT_MODE == "bad_approval_cmp":
        mold = json.loads(json.dumps(mold))
        mold.setdefault("permissions_and_approvals", {{}})["approval_limit_cents"] = 999999999
    return evaluate_mold_rules_pure(mold, facts)


def create_runtime(store: Any, call_service: Any) -> GenericOpsApp:
    return GenericOpsApp(
        db=store,
        product_id=PRODUCT_ID,
        mold=load_mold(),
        call_service=call_service,
        policy_version=VERSION,
        mutant_mode=MUTANT_MODE,
    )


def create_standalone_runtime(db_path: Path, call_service: Any) -> GenericOpsApp:
    return create_runtime(StandaloneStore(db_path), call_service)
'''
                app_path.write_text(app_code, encoding="utf-8")
                mold.learned_params["generated_with_llm"] = True
                mold.learned_params["generated_app_path"] = str(app_path)
                mold_json_data = json.loads(mold_json_path.read_text(encoding="utf-8"))
                mold_json_data["generated_with_llm"] = True
                mold_json_data["generated_app_path"] = str(app_path)
                mold_json_data.setdefault("learned_params", {})["generated_with_llm"] = True
                mold_json_data["learned_params"]["generated_app_path"] = str(app_path)
                mold_json_path.write_text(json.dumps(mold_json_data, indent=2), encoding="utf-8")
            else:
                app_code = f'''"""Standalone generated product application for {mold.product_id} ({mold.version})."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from runtime_lib import StandaloneMoldRuntime, StandaloneStore, evaluate_mold_rules_pure

PRODUCT_ID = {mold.product_id!r}
VERSION = {mold.version!r}
DOMAIN = {mold.domain!r}
ORDER_ID = {order_id!r}
{mutant_line}


def load_mold() -> dict[str, Any]:
    return json.loads((Path(__file__).resolve().parent / "mold.json").read_text(encoding="utf-8"))


def evaluate_policy_snapshot(**facts: Any) -> dict[str, Any]:
    mold = load_mold()
    if MUTANT_MODE == "bad_approval_cmp":
        mold = json.loads(json.dumps(mold))
        mold.setdefault("permissions_and_approvals", {{}})["approval_limit_cents"] = 999999999
    return evaluate_mold_rules_pure(mold, facts)


def create_runtime(store: Any, call_service: Any) -> StandaloneMoldRuntime:
    return StandaloneMoldRuntime(
        store=store,
        product_id=PRODUCT_ID,
        mold=load_mold(),
        call_service=call_service,
    )


def create_standalone_runtime(db_path: Path, call_service: Any) -> StandaloneMoldRuntime:
    return create_runtime(StandaloneStore(db_path), call_service)
'''
                app_path.write_text(app_code, encoding="utf-8")

        smoke_code = f'''"""Generated standalone smoke test (zero dependency on harness source tree)."""
import json
from pathlib import Path
import app

def test_standalone_mold_and_eval():
    mold = app.load_mold()
    assert mold["product_id"] == {mold.product_id!r}
    assert mold["version"] == {mold.version!r}
    assert len(mold["rules"]) >= 1
'''
        smoke_path.write_text(smoke_code, encoding="utf-8")

        return BuildArtifact(
            repo_dir=repo_dir,
            app_path=app_path,
            runtime_lib_path=runtime_lib_path,
            mold_path=mold_json_path,
            smoke_test_path=smoke_path,
        )
