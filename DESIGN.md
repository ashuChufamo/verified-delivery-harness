# Design Overview (Phase 0 & Phase 1 Vertical Slice)

## 1. Front Door & Authentication (`src/harness/server.py`, `src/harness/auth.py`)
- Exposes Factory contract v1 tools (`describe`, `submit_order`, `order_status`, `deliver`) using the Official MCP Python SDK (`MCPServer.streamable_http_app(stateless_http=True, json_response=True)`) mounted on both `/mcp` and `/`.
- `SimHoursAuthMiddleware` reads raw request bytes once, verifies `Authorization: Bearer <secret>` with `hmac.compare_digest`, validates `X-SimHours-Signature` (`t=<unix>,v1=<hex HMAC-SHA256("<t>.<raw_body>")>`) within `SIMHOURS_SIGNATURE_MAX_AGE_SECONDS` (default 300s), and replays the body downstream.

## 2. Discovery & Mold (`src/harness/world_client.py`, `src/harness/discovery.py`, `src/harness/mold.py`)
- `WorldClient` invokes `world_brief`, `world_ask`, `world_clock`, `practice_reset`, `mark_build_complete`, and `report_change_live` with retry/backoff on transient HTTP 429/502/503/504 errors.
- `DiscoveryEngine` classifies stakeholders by role, asks non-redundant role-specific questions (`<= 60` max), detects conflicts (including `R6` cap vs holiday store-credit bonus), and logs every Q&A to `conversations/<product_id>_<run_id>.jsonl`.
- `Mold` / `MoldRule` emits both `mold.json` and `MOLD.md` with source stakeholder, conversation provenance, preconditions, decision logic, exceptions, side effects, reason, `confirmed`/`default` status, policy version, and `check_id`.

## 3. Stage Loop, Routing & Ledger (`src/harness/router.py`, `src/harness/ledger.py`, `src/harness/budget.py`)
- `StageRouter` assigns deterministic execution (`deploy`, `gate_z3`) to tier 0 (`python-rule-engine`) and enforces sensitive-domain floors (`tier >= 2`), distinct examiner vs builder models, and budget clamping.
- `LedgerRecorder` records every stage atomically to SQLite (`ledger_entries`) and `ledger/<product_id>.jsonl`.
- `BudgetGuard` tracks per-run spend (`run_budgets`) and enforces an immediate kill switch when exceeded.

## 4. Examiner Isolation, Mutation Testing & Z3 Gate (`src/harness/examiner_isolation.py`, `src/harness/examiner.py`, `src/harness/z3_checks.py`)
- `ExaminerVault` stores holdout checks and verdicts under `SIMHOURS_EXAMINER_DIR`, strictly outside `SIMHOURS_WORKDIR/products/`. `IndependentExaminer.verify_full_isolation()` enforces path isolation, env non-leakage, and git history cleanliness.
- `IndependentExaminer.examine()` covers `R1`–`R12` + security/change checks (running money checks `>= 2` times), runs Z3 formal proofs (`refund_cap_cents`, `approval_threshold_cents`, `kit_proration_bound`), and executes a 7-mutant suite (`MUT-1`..`MUT-7`).
- `sanitize_for_builder()` strips holdout definitions so builders see only pass/fail counts and high-level behavioral failures.

## 5. Persistent Idempotency, Blue-Green Deployment & Traffic Channel (`src/harness/db.py`, `src/harness/runtime_manager.py`)
- **Transport idempotency** (`orders.order_id`, `deliveries.request_id`) is enforced inside SQLite `BEGIN IMMEDIATE` transactions.
- **Business idempotency** (`business_idempotency.idempotency_key`) is stored separately so duplicate approval events or repeated requests under new `request_id`s never repeat side effects.
- **Policy pinning** (`ticket_policies`) pins each `ticket_id` to the version active when opened, preserving the original policy across mid-shift upgrades.
- **Blue-green switch**: `BlueGreenRuntimeManager.deploy_candidate()` starts and health-checks `v(N+1)` before atomically flipping `active_version`, while in-flight `vN` executions complete outside the lock. Every delivery is logged to `deliveries/<run_id>.jsonl` with `served_by_version`.
