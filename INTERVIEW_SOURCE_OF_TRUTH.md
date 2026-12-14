# Interview Source of Truth

*Synchronized continuously with the current repository implementation.*

## 1. Repository & Infrastructure
- **Directory**: `/home/ashu/Documents/Tenx/verified-delivery-harness`
- **GitHub**: `https://github.com/ashuChufamo/verified-delivery-harness` (private)
- **Stack**: Python 3.12, FastAPI, Official MCP SDK (`mcp==2.3.0`, `MCPServer`), SQLite (`WAL` + `BEGIN IMMEDIATE`), `z3-solver`, `httpx`, `pytest`, Docker (`linux/amd64`).
- **Week 1 Reuse**: `routed-harness-week1` is untouched; its policy-clamped routing concepts (`StageRouter` in `src/harness/router.py`) are re-implemented in Python without Pi coupling.

## 2. Front Door & Startup Recovery (`src/harness/server.py`, `src/harness/auth.py`)
1. `SimHoursAuthMiddleware.__call__` bypasses `/healthz` & `/readyz`; all `/mcp` and `/` calls verify `Authorization: Bearer <secret>` (`hmac.compare_digest`) and `X-SimHours-Signature` (`t=<unix>,v1=<HMAC-SHA256("<t>.<raw_body>")>`) within 300s.
2. `MCPServer.streamable_http_app(stateless_http=True, json_response=True)` dispatches `describe`, `submit_order`, `order_status`, `deliver`.
3. On server/container startup, `OrderPipeline.rehydrate_existing_releases()` reloads persisted releases from SQLite into `BlueGreenRuntimeManager`, preserving in-flight/pending approvals across restarts.

## 3. Domain-Independent Discovery & Mold (`src/harness/discovery.py`, `src/harness/mold.py`)
1. `DiscoveryEngine.discover()` calls `world_brief()`, optionally `list_world_tools()` (`tools/list`), classifies stakeholders (`ops`, `finance`, `support`, `it`, `generic`), asks non-redundant role-specific questions (`<= 60` max), and logs every Q&A to `conversations/<product_id>_<run_id>.jsonl`.
2. Conflict detection queries `CONFLICT-CAP-VS-BONUS` (whether holiday `+10%` late-return store credit applies above `R6` paid cap and triggers `R10` approval at `$167.20 > $150`), approval boundary equality, and missing resilience/schedule requirements.
3. `_learn_parameters()` extracts operational thresholds (`approval_limit_cents`, `default_window_days`, `holiday_window_days`, `label_fee_cents`, `late_credit_bonus_pct`, `reply_signature`, `approval_channel`) from discovery answers/change orders and explicitly marks unconfirmed values in `explicit_defaults` (`status="default"`).
4. `validate_mold(mold)` verifies all 14 structural sections (`business_objectives`, `entities_and_relationships`, `decision_precedence`, `service_interfaces`, `permissions_and_approvals`, `state_transitions`, `financial_constraints`, `scheduled_events`, `failure_handling`, `acceptance_criteria`, `rules`, `explicit_defaults`, `evidence_references`, `conflicts_resolved`) before implementation.

## 4. Financial Policy Reconciliation (`R6` vs Holiday `E3 $167.20`)
- **Accounting separation**: In `evaluate_halden_trail()` (`src/harness/products/halden_trail.py`), late-return store credit computes `principal_payout_cents = min(after_label, cap_cents)` (strictly `<= paid - already_refunded`, `$152.00` on E3) and tracks promotional holiday bonus separately as `promo_bonus_cents = round_half_up(principal * 10 / 100)` (`$15.20` on E3), giving `payout_cents = $167.20`.
- **Z3 Proof (`src/harness/z3_checks.py`)**: `verify_principal_plus_promo_cap_cents()` proves `0 <= principal <= paid - already_refunded` AND `total_credit == principal + promo_bonus <= remaining + ceil(remaining * bonus_pct / 100)`.
- **Approval on E3 Acceptance**: When a customer accepts `$167.20` under `v2` (`approval_limit_cents = 15000`), `payout_cents (16720) > 15000` triggers `requires_approval = True` (`R10`), requesting `#refund-approvals` approval and returning `deferred`.
- **Unresolved Live Nuance**: Whether Sim Hours' live Halden world evaluates `$167.20` against `$150` using total credit (`$167.20 > $150`) or principal (`$152.00 > $150`) yields the same approval trigger (`True` in both cases!), while any other holiday item between `$136.37` and `$150.00` principal could differ; Discovery explicitly asks Finance to confirm.

## 5. Generalized Builder, Mold-Driven Runtime & Model Routing
- **Builder (`src/harness/builder.py`)**: `AutonomousBuilder.analyze_and_plan()` + `generate()` emit standalone `app.py`, `mold.json`, `MOLD.md`, and `test_app_smoke.py` inside harness-owned git repos with bounded repair cycles (`OrderPipeline.run_order`).
- **Runtime (`src/harness/policy_runtime.py`)**: `MoldDrivenApp` executes `returns_and_refunds` via `PolicyConfig.from_mold(mold)` and arbitrary domains via declarative `when` predicates + `decision_precedence`, `virtual_now` time deltas, integer-cent math, approval deferral, `schedule.*`, and SQLite business idempotency.
- **Model Routing (`src/harness/router.py`, `src/harness/gateway.py`)**: Enforces `DEFAULT_ALLOWLIST`, per-stage budgets, `25%` reserved change-order budget (`available_budget_for_order`), bounded retries, and `30s` provider cooldown on HTTP 429.

## 6. Independent Executable Examiner (`src/harness/examiner.py`)
- `IndependentExaminer.verify_full_isolation()` validates directory isolation, env non-leakage, and git history cleanliness.
- `examine_executable()` loads and executes the actual generated `repo_dir/app.py` inside a stripped-env subprocess (`SAFE_SUBPROCESS_ENV_KEYS`), calls `practice_reset_fn` between money-moving repeats (`money_repeats=2`), checks `Z3` invariants (`4` proofs × `2` repeats), and runs `run_executable_mutation_suite()` (`7/7` real executable mutants caught).
- `test_real_release_gate_blocks_broken_app_and_supports_repair` proves an unrepairable broken app is blocked (`state == failed`, zero releases) and a transient broken build triggers `repair` and succeeds.

## 7. Verification Status & Honest Limitations
- **Pytest**: `30 passed in 23.69s` (`0` failed, `0` skipped) across all unit, integration, adversarial, 40-ticket local simulation, and 2 synthetic unseen-domain rehearsals.
- **Evidence Audit**: `scripts/audit_evidence.py` reconciles `deliveries/`, `business_idempotency`, `ledger/`, `RELEASES.md`, `ISSUES.jsonl`, and git commits.
- **Distinction**: All 40-ticket simulation and Appointment/Inventory rehearsal outcomes are **LOCAL SYNTHETIC SIMULATIONS**, not live Sim Hours runs.
- **Known Limitations**:
  1. Live Sim Hours 5-minute contract check awaits `SIMHOURS_REGISTRATION_SECRET` in `.env`.
  2. Live GitHub bot repo creation (`HARNESS_GITHUB_TOKEN`) has not been exercised against GitHub API yet (bare/file remotes verified locally and in Docker).
  3. Unseen-domain prose-to-declarative-rule synthesis via `ModelGatewayClient` (when `world_brief` lacks structured rules) will require live `SIMHOURS_MODEL_*` gateway testing in Phase 3B/Friday prep.
