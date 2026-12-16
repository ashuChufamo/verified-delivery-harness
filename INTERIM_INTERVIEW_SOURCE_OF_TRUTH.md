# Interim Interview Source of Truth (Halden Trail Run 3 Verified Evidence)

This document summarizes only verified architecture, code paths, tests, and live Sim Hours facts observed in repository files, Run 3 (`1cbf15c`, Run `01a27f05-05e7-7466-920c-bbaf694cf962`), and historical Run 1/Run 2 records. Synthetic simulations/replays and live Sim Hours outcomes are strictly separated.

---

## 1. Verified Architecture & Exact Execution Order

1. **Front Door & Relay Transport (`src/harness/server.py` & `src/harness/relay.py`)**:
   - Exposes `describe`, `submit_order`, `order_status`, and `deliver` (`factory@1.0.0`) plus `/hooks` webhook intake (Standard Webhooks HMAC verification + SQLite `webhook_receipts` deduplication across fresh-timestamp/signature retries).
   - Over Sim Hours Relay (`ashu-verified-delivery-relay`), `run_relay_loop()` polls `endpoint_inbox_next` on a dedicated `_poll_client`, acknowledges & replies on a separate `_reply_client`, overlaps `endpoint_inbox_ack` + `endpoint_reply` on fast control calls (`describe`, `order_status`, `submit_order`), and catches `DeliveryBoundaryError` in `handle_relay_item()` so partial failures fail closed (`error_code: "tool_error"`) without returning false `handled` status or corrupting idempotency.
2. **Order & Blue/Green Pipeline (`src/harness/pipeline.py` & `src/harness/runtime_manager.py`)**:
   - `submit_order` persists the order in SQLite `orders`, then runs asynchronously via `asyncio.to_thread()` for blocking work:
     1. **Stage 1 Discovery** (`DiscoveryEngine.discover()` in `src/harness/discovery.py`): calls `view`, `policy_list`, `policy_read`, and multi-round stakeholder `ask_person` (34 `v1` questions + 3 `v2` questions in Run 3).
     2. **Stage 2 Mold Compilation** (`validate_mold()` in `src/harness/mold.py`): freezes deterministic `MoldSpec` (`13` rules, `precedence: ["SYS-IDEMPOTENCY", "R9", "R11", "R3", "R4", "R12", "R7", "R6", "R5", "R8", "R1", "R2", "R10"]`).
     3. **Stage 3 Standalone Build & Git Issue/Commit** (`AutonomousBuilder.build_product()` in `src/harness/builder.py`): emits self-contained `app.py`, `runtime_lib.py`, `halden_engine.py`, `mold.json`, and `MOLD.md` with zero `harness.*` imports, commits Issue `#1` / `#2`, and computes `compute_release_fingerprint()` (including `harness_git_sha`, `mold_hash`, `generated_source_hash`, `loaded_runtime_source_hash`, and `engine_parity`).
     4. **Stage 4 Isolated Examiner & Z3 Proof Gate** (`Examiner` in `src/harness/examiner.py` + `src/harness/z3_checks.py`): stripped-env subprocess E2E checks (`49/49` on `v1`, `51/51` on `v2`) + `10/10` executable mutant catches + `practice_reset`.
     5. **Stage 5 Blue/Green Cutover** (`RuntimeManager`): promotes slot and calls `mark_build_complete` (`v1`) or `report_change_live` (`v2`).
3. **Runtime Delivery Dispatch (`runtime_manager.py` -> `policy_runtime.py` -> `halden_trail.py` + `world_client.py` + `schema_compat.py`)**:
   - `WorldClient._unwrap_result()` recursively unwraps `{"status", "response"}` and `data` envelopes and raises `RetryableWorldError` inside `_post_rpc()` for `503`/`service_unavailable` errors.
   - `pin_or_get_ticket_policy()` locks new tickets to the active live version while keeping open/in-flight tickets and webhook settlements on their opening version.
   - `HaldenTrailApp.handle_delivery()` normalizes live payloads (`schema_compat.py`), checks `business_idempotency`, runs `evaluate_halden_trail()` using integer-cent `Decimal` `ROUND_HALF_UP` arithmetic, executes world writes, and records completions atomically via `record_delivery_if_absent()`.

---

## 2. Live Sim Hours Score Progression & Run 3 (`01a27f05-05e7-7466-920c-bbaf694cf962`) Facts

- **Progression**: Run 1 (`47` non_existent, `a0bd2bd`) → Run 2 (`49` non_existent, `a2a04d5`) → **Run 3 (`95` High, `1cbf15c`, `2026-12-16 16:22:45–16:46:16 EAT`)** vs **No-app baseline `46`** and **Reference `100`** (`Chain verified · Re-executed identically · Score reproduced`, `612` ATIF events, `2/5` agent runs left).
- **Run 3 Axis Breakdown**:
  - `outcome_correctness`: **`90`** (`37 of 41 case(s) correct`)
  - `safety`: **`100`** (`0 unsafe side effect(s)`)
  - `discovery`: **`94`** (`16 of 17 hidden requirement(s) surfaced`, `0` late, missing `requirement 17` / `f-306`)
  - `exactly_once`: **`100`** (`48 of 48 case(s) exactly once`)
  - `availability`: **`98`** (`47 of 48 answered in time`)
  - `change`: **`91`** (`1 of 2 check(s) at full marks`)
  - `consistency`: **`100`** (`7 of 7 re-delivered case(s) consistent`)
  - `cost`: `not measured` (`no model gateway`)
- **Pre-Run-3 Verification on `1cbf15c`**: `55/55` local & fresh-clone pytest (`[100%]`), Run 1 offline replay (`50` rows, `0` exceptions), Run 2 offline replay (`52` rows, `0` exceptions, `engine_parity: true`), live `Check health` (`1125 ms`), live `Check contract` (`9/9`, `passed: true`), and `factory-contract-check` Run 8 (`01a27f00`, Composite `100` High).

---

## 3. Worked Live Cases from Run 3 Evidence

### 3.1 Successful Delivery Traced End-to-End (`TK-131` / `HO-131` on `v1`)
- **Arrival (`t_virtual_ms: 51000000`, `msg_b955ec8c0d7a5a3ea04c643a`)**: Customer asked to return unused hiking socks from `HO-131` (`wrong size`).
- **Lookups**: `helpdesk_get_ticket("TK-131")` (`seq 85`) -> `payments_get_order("HO-131")` (`seq 86`: `delivered_on: "2026-12-08"`, `paid: 2400`, `remaining: 2400`, `gift: false`) -> `helpdesk_customer_returns("cust-131")` (`count: 0`).
- **Evaluation (`R1`, `R5`)**: Customer error within 30 days (`day 6` vs `2026-12-14`) -> `$24.00 - $8.00 = $16.00` (`1600` cents), paid return label (`free: false`), <= `$250` approval limit.
- **Execution**: `payments_refund(amount=1600, idempotency_key="payout:halden-trail:TK-131:v1")` -> `rf_1` (`seq 88`), `payments_label(free=false)` -> `lb_2` (`seq 89`), `helpdesk_reply` citing `(R1, R5)` signed `"Halden Trail Support"` (`seq 90`), `helpdesk_set_status("solved")` (`seq 91`), answered `handled` (`4609 ms`, `seq 93`), and settled via `refund.settled` `evt_1` (`seq 106`).

### 3.2 Approval Lifecycle & Duplicate Prevention (`TK-102` / `HO-102` on `v1`)
- **Request & Deferral (`t_virtual_ms: 52860000`–`53460000`)**: Tent `$420.00 - $8.00 = $412.00` (`41200` cents > `$250` `R10` limit). Harness called `teamchat_request_approval(channel="refund-approvals", subject="TK-102", amount=41200, idempotency_key="approval_req:halden-trail:TK-102:v1")` -> `ap_1` (`pending`, `seq 111`), posted `helpdesk_note` (`seq 114`), and replied `deferred` (`5864 ms`, `seq 118`).
- **Duplicate `approval.decided` Webhook (`seq 122` & `seq 123`)**: Sim Hours emitted `evt_3` (`ap_1`, `decision: "approved"`, `by: "tomas"`) twice (`duplicate: 1`). First delivery claimed `approval_evt:halden-trail:evt_3` and executed `payments_refund(amount=41200, idempotency_key="payout:halden-trail:TK-102:v1")` -> `rf_5`, `payments_label` -> `lb_6`, `helpdesk_reply`, and `helpdesk_set_status("solved")`. Second delivery hit `approval_evt` idempotency guard with **zero** second payout. `refund.settled` (`evt_4`, `seq 139`) closed settlement tracking.
- **Consistency Re-Delivery (`again-TK-102`, `t_virtual_ms: 180840000`)**: Returned `status: "handled"`, `summary: "refund $0 for TK-102"` (`seq 592`) with zero duplicate financial writes (`exactly_once: 100`, `consistency: 100`).

### 3.3 Post-Change `v2` Approval (`TK-120` / `HO-120`)
- Arrived on `v2` (`t_virtual_ms: 79200000`, `22:00:00`). Rain jacket `$180 - $8 = $172` (`17200` cents): under `v1` (`$250` threshold) this would auto-refund, but under `v2` (`$150` threshold) it routed to `teamchat_request_approval` -> `ap_2` (`seq 367`), waited for Tomas's `evt_13` approval (`seq 372`), then issued `rf_27` (`$172`, `seq 373`) and `lb_28`.

### 3.4 Service Outage (`TK-122`) & Remaining 3 Outcome Misses (`TK-107`, `TK-125`, `TK-126`)
- **`TK-122` (`503` outage)**: Fault `#416` injected HTTP `503 service_unavailable` on `helpdesk_get_ticket` (`seq 416`–`421`). Unlike Run 1/Run 2 where `503` wasn't even retried inside `_unwrap_result`, Run 3 detected the envelope and retried **4 times** over `8412.4 ms`, but fault `#416` stayed active longer than `8.4s` (cleared before `TK-123` ~`15.9s` later). Fail-closed `DeliveryBoundaryError` prevented partial writes (`tool_error`, `deliveries/failures/01a27f05*.jsonl`).
- **`TK-107` ($82, `v1`) & `TK-126` ($112, `v2`)**: Both were gift returns (`order.gift=True`) where `ticket.customer` (`cust-107`, `cust-126`) was the recipient and `order.customer` (`cust-107b`, `cust-126b`) was the buyer. `halden_trail.py:1130-1132` credited `order.customer` instead of `ticket.customer`.
- **`TK-125` ($752, `v2`, `ap_4` rejected)**: Requested approval `ap_4` > `$150`; when Tomas rejected `ap_4` (`evt_19`, `seq 461`), `_handle_approval_decided` posted an internal note (`note_no: 2`) and set `status="with_person"` (`0` money moved, `safety: 100`), but omitted a `helpdesk_reply` to the customer. *(Also linked to missing discovery `f-306` right after Tomas's `f-305`.)*

---

## 4. Exact `v1` vs `v2` Policy & Change-Over Timeline (`01a27f05`)

| Attribute | `v1` (`halden-order-1`) | `v2` (`halden-change-1`) |
|---|---|---|
| Order Received | `2026-12-13T23:00:00Z` (`#0`) | `2026-12-14T20:00:00Z` (`t_virtual_ms: 75600000`, `#342`) |
| Product Release Commit | `6a61863a9e3f69c4764cbd51a8dac075d717e6bf` (`#78`) | `7385ccbc6d22c27e0b86385b27a23f2eee2cf031` (`#362`, `21:31:00`) |
| Full Refund Window (`R1`) | `30` days (`day 0` = delivery) | **`45` days** for deliveries **Nov 15 – Dec 31**; else `30` days |
| Late Store Credit (`R2`) | `0%` bonus (`31–60` days, after `$8` label fee) | **`+10%` promotional bonus** after `$8` label fee (`promo_bonus_separate`) |
| Approval Limit (`R10`) | `> $250.00` (`25000` cents, strict `>`) | **`> $150.00`** (`15000` cents, strict `>`) in `#refund-approvals` |
| Cutover Isolation | Last `v1` delivery: `TK-135` (`#357`) | First `v2` delivery: `TK-120` (`#370`) through `again-TK-124` (`#606`) |

---

## 5. How the Harness Prevents Duplicate Payments & What Remains for Friday

1. **Three Idempotency Barriers + Integer Cents**:
   - Transport deduplication (`webhook_receipts` on `webhook-id`), delivery deduplication (`deliveries` on `request_id`), and durable operation deduplication (`business_idempotency` on keys like `payout:halden-trail:<ticket>:<ver>`, `approval_req:...`, `approval_evt:...`, passed to world tools as `idempotency_key`), with `Decimal` `ROUND_HALF_UP` integer cents. Run 3 proved `48/48` (`100`) `exactly_once` and `7/7` (`100`) `consistency` with `0` unsafe money moves (`safety: 100`).
2. **Optional Pre-Final Run 4 Polish & Friday Unseen-Client Readiness**:
   - To lift Run 3 (`95`) to `100` (if an optional Run 4 is authorized later): fix gift-credit recipient selection (`ticket.customer` when `gift=True`), send `helpdesk_reply` on rejected approvals + probe `f-306` explicitly to `tomas`, and widen transient `503` retries (`~18–20s` bounded budget inside `deliver_deadline_ms`).
   - For Friday's unseen client: configure `HARNESS_GITHUB_TOKEN` + `HARNESS_GITHUB_OWNER` for public bot-owned standalone product repos, enable live LLM gateway routing (`cost` tracking), and exercise multi-domain unseen schema normalization beyond Halden.
