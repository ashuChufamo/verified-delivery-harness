# Interview Source of Truth

*Synchronized continuously with the current repository implementation.*

## 1. Repository & Stack
- **Directory**: `/home/ashu/Documents/Tenx/verified-delivery-harness`
- **Stack**: Python 3.12, FastAPI, Official MCP SDK (`mcp==2.3.0`, `MCPServer`), SQLite (`WAL` + `BEGIN IMMEDIATE`), `z3-solver`, `httpx`, `pytest`, Docker (`linux/amd64`).
- **Week 1 Reuse**: `routed-harness-week1` is untouched; its policy-clamped routing concepts (`StageRouter` in `src/harness/router.py`) are re-implemented in Python without Pi coupling.

## 2. Front Door Execution Order (`src/harness/server.py`, `src/harness/auth.py`)
1. Incoming HTTP request hits `SimHoursAuthMiddleware.__call__`.
2. `/healthz` and `/readyz` bypass auth; all MCP calls on `/mcp` and `/` require:
   - `Authorization: Bearer <SIMHOURS_REGISTRATION_SECRET>` verified via `hmac.compare_digest`.
   - `X-SimHours-Signature: t=<unix>,v1=<hex>` verified via `verify_simhours_request` over `f"{t}.".encode("utf-8") + raw_body` within `SIMHOURS_SIGNATURE_MAX_AGE_SECONDS` (300s).
3. Body bytes are replayed downstream to `MCPServer.streamable_http_app(stateless_http=True, json_response=True)`.
4. Tools exposed:
   - `describe()` -> returns `contract_version: "1"`, `harnesses`, `models`.
   - `submit_order(...)` -> `db.create_or_get_order(...)` (idempotent on `order_id`), enqueues `OrderPipeline.run_order` via `asyncio.create_task` and returns immediately.
   - `order_status(order_id)` -> reads `orders` table in SQLite.
   - `deliver(...)` -> `BlueGreenRuntimeManager.dispatch_delivery(...)`.

## 3. Idempotency Separation (`src/harness/db.py`, `src/harness/runtime_manager.py`)
- **Transport Idempotency**:
  - `orders` table primary key `order_id`: `create_or_get_order` returns existing order without re-enqueueing.
  - `deliveries` table primary key `request_id`: `get_delivery` / `record_delivery_if_absent` returns exact first JSON result (`status`, `served_by_version`, `summary`) without invoking app handler.
- **Business Idempotency**:
  - `business_idempotency` table primary key `idempotency_key`: `claim_business_operation` atomically claims domain keys (e.g., `<product_id>:<kind>:<event_or_ticket_id>`) so repeated requests under *different* `request_id`s or duplicate `approval.decided` events do not repeat side effects.
- **Ticket Policy Pinning**:
  - `ticket_policies` table (`PRIMARY KEY (product_id, ticket_id)`): `pin_or_get_ticket_policy` records the active policy version when a ticket first arrives, preserving it across mid-shift upgrades.

## 4. Pipeline Stages, Examiner Isolation & Z3 (`src/harness/pipeline.py`, `src/harness/examiner_isolation.py`, `src/harness/z3_checks.py`)
1. `discover`: `WorldClient.world_brief()` (logs `world_ask` to `conversations/`).
2. `implement`: Generates `mold.json` (each decision carries `reason` and `is_default`) and product code in `SIMHOURS_WORKDIR/products/<product_id>`, asserts `ExaminerVault.assert_builder_isolated(repo_dir)`, creates issue & commit via `HarnessGitManager.commit_and_push_release` (with `check_friday_timestamp_gate` blocking Friday commits before `2026-12-18T06:00:00Z`).
3. `examine_and_gate`: `ExaminerVault` stores holdouts under `SIMHOURS_EXAMINER_DIR` outside builder reach; runs `run_all_money_invariants()` (`verify_refund_cap_cents`, `verify_approval_threshold_cents`, `verify_kit_proration_bound`) with `repeats=2` + a mutation check (`verify_refund_cap_cents` with unguarded mutant). Builders receive only `ExaminerVault.sanitize_for_builder(verdict)`.
4. `deploy`: `BlueGreenRuntimeManager.deploy_candidate()` health-checks candidate before atomic `active_version` swap, records release in SQLite + `RELEASES.md`, and calls `mark_build_complete` or `report_change_live`.
5. Every stage records cost, tokens, duration, outcome, and commit SHA in `LedgerRecorder` (`ledger/<product_id>.jsonl` + SQLite `ledger_entries`).

## 5. Verification & Known Limitations (Current Milestone)
- **Verified Pytest Suite**: `14 passed in 1.46s` via `.venv/bin/pytest -v` covering:
  - `tests/test_auth.py` (4 tests): valid Bearer+HMAC, bad Bearer, body tampering, stale timestamp.
  - `tests/test_budget_killswitch.py` (2 tests): spend exhaustion kill switch, manual kill switch.
  - `tests/test_db_idempotency.py` (1 test): `order_id`, `request_id`, separate `business_idempotency`, `ticket_policies` pinning.
  - `tests/test_examiner_isolation.py` (2 tests): vault path isolation, verdict sanitization.
  - `tests/test_front_door_mcp.py` (2 tests): signed MCP `/mcp` & `/` end-to-end (`describe`, `submit_order`, `order_status`, `deliver`, blue-green `v1`->`v2` upgrade with ticket pinning, bare remote commit verification, ledger & `RELEASES.md`), Friday pre-launch commit gate.
  - `tests/test_z3_invariants.py` (3 tests): refund cap, approval boundary, kit proration proofs + 2 caught mutants.
- **Known Limitations**:
  - Discovery currently performs `world_brief` only in the vertical slice; multi-turn `world_ask` synthesis and Halden Trail domain rules engine are next (Phase 2).
  - `ModelGatewayClient` is wired for OpenAI-compatible endpoints and budget tracking, not yet driven by an autonomous code-generation loop (Phase 3).
  - Docker `linux/amd64` build (`Dockerfile`) and live Sim Hours contract check (with `ngrok` + registration secret) are pending next verification.
