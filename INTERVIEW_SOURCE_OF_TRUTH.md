# Interview Source of Truth

*Synchronized continuously with the current repository implementation.*

## 1. Repository & Architecture Partition
- **Directory**: `/home/ashu/Documents/Tenx/verified-delivery-harness`
- **GitHub**: `https://github.com/ashuChufamo/verified-delivery-harness` (private)
- **Domain-Independent Harness Core**: `server.py`, `auth.py`, `db.py`, `budget.py`, `ledger.py`, `router.py`, `gateway.py`, `world_client.py`, `git_ops.py`, `mold.py`, `discovery.py`, `prose_compiler.py`, `builder.py`, `policy_runtime.py`, `runtime_manager.py`, `pipeline.py`, `examiner_isolation.py`.
- **Halden-Specific Domain Logic**: `src/harness/products/halden_trail.py` (`evaluate_halden_trail`, `HaldenTrailApp`, `PolicyConfig`) and Halden spec cases in `src/harness/examiner.py` (`build_halden_spec_cases`, `run_executable_mutation_suite`).
- **Standalone Generated Product Artifacts** (`workdir/products/<product_id>/`): `app.py`, `runtime_lib.py` (plus `halden_engine.py` for Halden), `mold.json`, `MOLD.md`, `test_app_smoke.py` — **zero imports from `harness.*`**, runnable standalone with `PYTHONPATH=<repo_dir>`.
- **Week 1 Attribution**: `routed-harness-week1` is preserved unchanged; its tier-floor & cost-aware routing principles are adapted natively in `src/harness/router.py` without Pi dependency.

## 2. Front Door, Discovery & Mold Execution Order
1. `SimHoursAuthMiddleware` (`src/harness/auth.py`) enforces Bearer + `X-SimHours-Signature` (`300s` replay window) on `/mcp` and `/`.
2. `MCPServer` (`mcp==2.3.0`) exposes `describe`, `submit_order` (async background + `order_id` idempotency), `order_status`, `deliver` (`request_id` idempotency).
3. `DiscoveryEngine.discover()` (`src/harness/discovery.py`) calls `world_brief()`, `list_world_tools()`, and `world_ask()` (`<=60` Qs), logs provenance to `conversations/`, detects conflicts (`CONFLICT-CAP-VS-BONUS`), synthesizes rules via `ModelGatewayClient` (when configured) or `compile_rules_from_prose()` (`src/harness/prose_compiler.py`), and validates 14 sections via `validate_mold()`.
4. `AutonomousBuilder` (`src/harness/builder.py`) emits standalone `app.py` + `runtime_lib.py`; `HarnessGitManager` (`src/harness/git_ops.py`) creates issues & commits with Friday `2026-12-18T06:00:00Z` gate.

## 3. Financial Reconciliation & Z3 Formal Proofs (`src/harness/z3_checks.py`)
- **R6 vs E3 `$167.20`**: `principal_payout_cents = min(after_label, paid - already_refunded)` (`$152.00 <= $160.00` strictly obeys R6) + `promo_bonus_cents = round_half_up(principal * 10 / 100)` (`$15.20`) = `$167.20`. Accepting `$167.20` under `v2` (`$150` limit) sets `requires_approval=True` (`R10`).
- **Non-Tautological Z3 Proofs**:
  1. `verify_refund_cap_cents`: `already + capped <= paid`, `capped >= 0`.
  2. `verify_sequential_kit_cap_with_half_up`: models exact `(2*num + den)/(2*den)` half-up rounding across two sequential partial kit returns (`p1+p2 == sum_list`), proving cumulative sum `<= kit_paid` WITH R6 cap and producing counterexample `kit_paid=1, p1=50, p2=50 -> 1+1=2 > 1` WITHOUT R6 cap.
  3. `verify_principal_plus_promo_cap_cents`: proves principal `<= remaining` and promotional bonus `<= round_half_up(remaining * pct / 100)`, producing counterexample when `allow_promo_above_paid=False`.
  4. `verify_approval_threshold_cents`: parses actual source AST (`extract_approval_operator_from_source`) comparing `>` vs `>=` against specification; catches `bad_approval_cmp` mutant.
  5. `verify_kit_proration_bound`: proves single-part `ROUND_HALF_UP` proration in `[0, kit_paid]`.

## 4. Examiner Isolation, Change-Over & Cost Evidence
- **Examiner Isolation**: `ExaminerVault` sets `0700`/`0600` perms outside builder dir; `IndependentExaminer.examine_executable()` runs standalone `app.py` inside stripped-env subprocess (`SAFE_SUBPROCESS_ENV_KEYS`, `PYTHONPATH=repo_dir`), calls `practice_reset_fn` per money repeat, catches `7/7` executable mutants, and blocks broken builds.
- **Change-Over Stress (`tests/test_changeover_stress.py`)**: Verified slow in-flight `v1` completion during `v2` swap, cross-boundary duplicate idempotency, pending `v1` approval resolution after restart & `v2` deploy, failed health-check rollback, and `live_notify_retry_pending` on failed `report_change_live`.
- **Controlled Routing Benchmark (`scripts/benchmark_routing.py`, local mock gateway)**: Deterministic app reduces 40-ticket cost from `$0.0810` (single Tier-3 model) to `$0.004395` (`$0.00/delivery`); narrow Tier-1 NLU extraction costs `$0.005595` (`$0.000030/delivery`).

## 5. Local vs Live Evidence Distinction & Known Limitations
- **Local/Synthetic Only**: 40-ticket simulation, Rehearsals A & B, Blind 4th-domain test (`Apex Field Equipment`), routing benchmark, and `--internal` Docker sandbox run all used local mock services/gateways.
- **Live Sim Hours Status (`2026-12-19`)**: Halden Run 3 (`01a27f05-05e7-7466-920c-bbaf694cf962`) achieved `95/100`; Factory Contract Check (`01a28e0d-83d6-733f-a3cc-bd4e87f4553e` @ `69247ac`) achieved `100/100` across all axes (`5/5` outcomes, `5/5` exactly-once, `5/5` availability, `2/2` change, `0` misses). Larkspur Pantry Run `01a28e65-5d85-7716-aac4-c22525b67104` scored `30` (`Non-existent`, `6/9` left; `$0.012985` spend; `v1` `1defce24`, `v2` `9cf2e4a2`; `discovery: 14`, `outcome_correctness: 5`, `safety: 25`, `exactly_once: 97`, `availability: 93`, `change: 0`, `consistency: 43`). Remediated `discovery.py` (all-persona generic interview + `policy_pages` + 2 adaptive LLM rounds), `schema_compat.py` (quantity `3 x 12.50` + admin injection phrases), `unseen_llm.py` (`{req_id}` key guard + full tool workflow synthesis), and `world_client.py` (`20s` live tool deadline).
- **Unseen-Domain Multi-Provider Routing (`src/harness/gateway.py`, `src/harness/unseen_llm.py`)**: Uses Gemini (`gemini-3.1-flash-lite-preview` for discover/analyze/generate/repair) + OpenRouter (`anthropic/claude-haiku-5.5` for independent black-box E2E examine under `$2.95` cap) + NVIDIA NIM fallback when `model_gateway` is not supplied by the scenario.
