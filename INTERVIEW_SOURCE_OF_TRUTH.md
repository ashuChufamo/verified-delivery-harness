# Interview Source of Truth

*Synchronized continuously with the current repository implementation.*

## 1. Repository & Infrastructure
- **Directory**: `/home/ashu/Documents/Tenx/verified-delivery-harness`
- **GitHub**: `https://github.com/ashuChufamo/verified-delivery-harness` (private)
- **Stack**: Python 3.12, FastAPI, Official MCP SDK (`mcp==2.3.0`, `MCPServer`), SQLite (`WAL` + `BEGIN IMMEDIATE`), `z3-solver`, `httpx`, `pytest`, Docker (`linux/amd64`).
- **Docker Verified Metrics**: `amd64/linux`, image size `370,114,203` bytes (~353 MiB), startup `1.736s`, RAM `71.03MiB`, persistent SQLite verified across `docker rm -f` + recreate on `PORT=9123`.
- **Week 1 Reuse**: `routed-harness-week1` is untouched; its policy-clamped routing concepts (`StageRouter` in `src/harness/router.py`) are re-implemented in Python without Pi coupling.

## 2. Front Door Execution Order (`src/harness/server.py`, `src/harness/auth.py`)
1. `SimHoursAuthMiddleware.__call__` bypasses `/healthz` & `/readyz`; all `/mcp` and `/` calls verify `Authorization: Bearer <secret>` (`hmac.compare_digest`) and `X-SimHours-Signature` (`t=<unix>,v1=<HMAC-SHA256("<t>.<raw_body>")>`) within 300s.
2. `MCPServer.streamable_http_app(stateless_http=True, json_response=True)` dispatches `describe`, `submit_order`, `order_status`, `deliver`.
3. On server/container startup, `OrderPipeline.rehydrate_existing_releases()` reloads persisted releases from SQLite into `BlueGreenRuntimeManager`, preserving in-flight/pending approvals across restarts.

## 3. Discovery & Versioned Mold (`src/harness/discovery.py`, `src/harness/mold.py`)
1. `DiscoveryEngine.discover()` calls `world_brief()`, classifies stakeholders (`ops`, `finance`, `support`, `it`, `generic`), asks non-redundant role-specific questions (`<= 60` max), and logs every Q&A to `conversations/<product_id>_<run_id>.jsonl`.
2. Conflict detection explicitly queries `CONFLICT-R6-BONUS` (whether the holiday `+10%` late-return store credit bonus applies above `R6` paid cap, e.g., E3 `$167.20 > $160` paid), approval boundary equality, and multi-item label fees.
3. Emits `mold.json` + `MOLD.md` with 12 required fields per rule (`rule_id`, `description`, `source_stakeholder`, `source_conversation_ref`, `preconditions`, `decision_logic`, `exceptions`, `required_side_effects`, `reason`, `status`, `applicable_policy_version`, `check_id`).

## 4. Halden Trail Deterministic Engine (`src/harness/products/halden_trail.py`)
- **Money**: Exact integer cents (`int`) + `Decimal(..., ROUND_HALF_UP)` in `to_cents()` and `round_half_up_ratio()`.
- **Dates**: `parse_virtual_date(virtual_now)` — never wall-clock time. Holiday eligibility: `is_holiday_delivery()` checks `Nov 15 <= delivery_date <= Dec 31`.
- **Untrusted NLU Separation**: `extract_customer_signals()` extracts read-only observations (`CustomerSignals`) and flags `prompt_injection_detected` (logged via `helpdesk_note`), never allowing text to alter refund amounts or skip approvals.
- **Execution Order (`evaluate_halden_trail`)**:
  1. `R9` (`order is None`) → `waiting_on_customer`, zero side effects.
  2. `R11` (`injury_or_safety`, `legal_threat`, `open_dispute`, `customer_returns_90d > 3`) → `with_person`, zero money moves.
  3. Item valuation: `R12` kit proration → `R7` 15% incomplete deduction → `R6` cap (`paid - already_refunded`).
  4. `R3` defect within 1 year (overrides `R4` final sale): `payments_replacement` first; if out of stock or declined, full refund + `shipping_fee_cents` (`R5`) and free label (`R8` credit if gift).
  5. `R4` non-defective final sale → decline; `days > 60` → decline (`R2`).
  6. `0 <= days <= window` (`30` in `v1`, `45` for holiday orders in `v2`): deduct `$8` (`800` cents) label once per return (`0` + shipping refund if company error); gift → `store_credit` (`R8`), else `refund` (`R1`).
  7. `window < days <= 60` (`R2`): deduct `$8` once; in `v2`, add `+10%` bonus after label fee (`E3 = $167.20`); offer credit or exchange (`waiting_on_customer`).
  8. `R10` approval: strictly `payout_cents > limit` (`25000` in `v1`, `15000` in `v2`) calls `teamchat_request_approval` + `helpdesk_note` + returns `deferred`.
- **Timeout-After-Payment & Duplicates**: `_execute_payout` passes deterministic `idempotency_key` (`payout:<product_id>:<ticket_id>:<version>`), records `payout` completion in `business_idempotency` on success, and tracks `label` and `reply` keys independently so retry after timeout never double-refunds.

## 5. Independent Examiner & Mutation Testing (`src/harness/examiner.py`)
- `IndependentExaminer.verify_full_isolation()` checks builder path isolation, env var non-leakage, and git history cleanliness.
- `examine()` runs 15 holdout checks (`R1`–`R12`, `CHK-SEC-INJ`, `CHK-V2-HOLIDAY`) + 3 Z3 proofs (`repeats=2` on money-moving checks = `33/33` checks).
- `run_mutation_suite()` plants 7 mutations (`MUT-1`..`MUT-7`) and catches `7/7` (`0` surviving mutants).

## 6. Verification & Local Simulation (`RESULTS.md`)
- `pytest -v`: `23 passed in 4.02s` (`0` failed, `0` skipped).
- `scripts/run_local_simulation.py` (**LOCAL SIMULATION**, NOT Sim Hours): `40` synthetic tickets (`46` deliveries including scheduled event, approvals, duplicates, 503s, `v1`→`v2` switch, prompt injection), `0` unauthorized money moves, `8` ledger entries, `2` git commits verified.
- **Known Limitations**: Live Sim Hours contract check awaits Sim Hours registration; Phase 3 general-purpose app synthesis for unseen Friday clients not yet built.
