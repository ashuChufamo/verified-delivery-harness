# Design Overview (Verified Delivery Harness)

## 1. Front Door & Authentication (`src/harness/server.py`, `src/harness/auth.py`)
- Exposes Factory contract v1 tools (`describe`, `submit_order`, `order_status`, `deliver`) via Official MCP SDK (`MCPServer.streamable_http_app(stateless_http=True, json_response=True)`) mounted on `/mcp` and `/`.
- `SimHoursAuthMiddleware` verifies `Authorization: Bearer <secret>` (`hmac.compare_digest`) and `X-SimHours-Signature` (`t=<unix>,v1=<HMAC-SHA256("<t>.<raw_body>")>`) within 300s, bypassing only `/healthz` and `/readyz`.

## 2. Generalized Discovery, Prose/LLM Synthesis & Mold (`src/harness/discovery.py`, `src/harness/prose_compiler.py`, `src/harness/mold.py`)
- `WorldClient` (`src/harness/world_client.py`) separates `factory_token` (discovery, `practice_reset`, `mark_build_complete`, `report_change_live`) from `app_token` (live shift services), discovers tools via `tools/list`, logs `world_ask` to `conversations/`, and retries transient `429/502/503/504`/timeouts.
- `DiscoveryEngine` classifies stakeholders by role, conducts multi-round questioning (`<= 60` max), detects conflicts (including `CONFLICT-CAP-VS-BONUS` and threshold boundaries), and compiles a 14-section `Mold` validated by `validate_mold()`.
- When `SIMHOURS_MODEL_OPENAI_BASE_URL` + `SIMHOURS_MODEL_API_KEY` (or `order.model_gateway`) are configured, `analyse_mold` synthesizes structured `MoldRule`s via `ModelGatewayClient`; otherwise `compile_rules_from_prose()` extracts thresholds, windows, deductibles, escalations, and tool bindings deterministically from stakeholder prose.

## 3. Standalone Code Generation, Stage Routing & Ledger (`src/harness/builder.py`, `src/harness/router.py`, `src/harness/gateway.py`, `src/harness/ledger.py`)
- `AutonomousBuilder` emits standalone product repositories (`app.py`, `runtime_lib.py`, optional `halden_engine.py`, `mold.json`, `MOLD.md`, `test_app_smoke.py`) with **zero `harness.*` imports**, executable independently of the harness source tree.
- `StageRouter` (adapting Week 1 `routed-harness-week1` policy-clamping concepts) enforces `DEFAULT_ALLOWLIST`, sensitive-domain tier floors, per-stage budgets, `25%` reserved change-order budget, and `ModelGatewayClient` `30s` 429 cooldown.
- `LedgerRecorder` logs every stage to SQLite (`ledger_entries`) and `ledger/<product_id>.jsonl`, guarded by `BudgetGuard`.

## 4. Examiner Isolation, Z3 Proofs & Release Gate (`src/harness/examiner_isolation.py`, `src/harness/examiner.py`, `src/harness/z3_checks.py`)
- `ExaminerVault` stores holdouts under `SIMHOURS_EXAMINER_DIR` (`0700` dir / `0600` files) outside `SIMHOURS_WORKDIR/products/`, strips secrets/paths from builder contexts, and returns only `sanitize_for_builder(verdict)`.
- `IndependentExaminer.examine_executable()` runs generated `app.py` inside a stripped-env subprocess (`PYTHONPATH=repo_dir` only) with `practice_reset` per money-moving repeat, runs AST-linked + `ROUND_HALF_UP` Z3 proofs (`z3_checks.py`), and enforces bounded repair before blocking invalid releases.

## 5. Persistent Idempotency, Blue-Green Deployment & Traffic Channel (`src/harness/db.py`, `src/harness/runtime_manager.py`, `src/harness/pipeline.py`)
- SQLite (`WAL` + `BEGIN IMMEDIATE`) separates transport idempotency (`order_id`, `request_id`), business idempotency (`business_idempotency`), and ticket policy pinning (`ticket_policies`).
- `BlueGreenRuntimeManager` health-checks candidate `v(N+1)` before atomic `active_version` cutover while `vN` finishes in-flight work, rehydrates persisted slots across restarts, and records `deliveries/<run_id>.jsonl`.
- Failed `report_change_live` notifications record `live_notify_retry_pending` without rolling back `v2` or duplicating payouts.
