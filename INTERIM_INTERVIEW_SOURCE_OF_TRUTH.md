# Interim Interview Source of Truth (Halden Trail Run 1 Verified Evidence)

This document summarizes only verified architecture, code paths, tests, and live Sim Hours Run 1 facts observed in repository files and Run 1 artifacts (`a0bd2bd`, Run `01a27dac-e2d2-7354-b1c3-29880531fda6`). Local benchmarks/simulations and live Run 1 outcomes are strictly separated.

---

## 1. Verified Architecture & Exact Execution Order

1. **Front Door (`src/harness/server.py` & `src/harness/relay.py`):**
   - Exposes `describe`, `submit_order`, `order_status`, and `deliver` (Factory contract v1) plus `/hooks` webhook intake, verified with Standard Webhooks (`webhook-id`, `webhook-timestamp`, `webhook-signature`) and SQLite `webhook_receipts` deduplication across fresh-timestamp/signature retries.
   - In live Sim Hours Run 1, the harness connected outbound via the **Relay** transport (`ashu-verified-delivery-relay`, `endpoint_inbox_next` -> `endpoint_inbox_ack` -> `dispatch_tool` -> `endpoint_reply`).
2. **Order & Blue/Green Pipeline (`src/harness/pipeline.py` & `src/harness/runtime_manager.py`):**
   - `submit_order` persists order state in SQLite `orders`, runs **Stage 1 Discovery** (`DiscoveryEngine.discover()`), **Stage 2 Mold Compilation** (`validate_mold()`), **Stage 3 Standalone Build & Git Issue/Commit** (`AutonomousBuilder.build_product()`), **Stage 4 Isolated Examiner & Z3 Proof Gate** (`Examiner`), and **Stage 5 Blue/Green Deployment** (`RuntimeManager` slot activation + `mark_build_complete` or `report_change_live`).
   - All stage transitions, timings, and token/cost figures are appended to `ledger/<product_id>.jsonl` and SQLite `ledger_entries`.
3. **Runtime Delivery Dispatch (`runtime_manager.py:160-230` -> `policy_runtime.py:125` -> `halden_trail.py:840-1470`):**
   - Locks version resolution via `pin_or_get_ticket_policy()` (new tickets pin the active live version; replies/approvals/retries stay on the version that opened the ticket; active slots drain via `in_flight` tracking).
   - Executes `HaldenTrailApp.handle_delivery()`, atomically records completed deliveries (`record_delivery_if_absent`), and logs to `deliveries/<run_id>.jsonl`.

---

## 2. Live Sim Hours Run 1 (`01a27dac-e2d2-7354-b1c3-29880531fda6`) Facts

- **Run Window & Result:** `2026-12-16T07:06:51.986970Z` – `07:27:38.766072Z` (`closed`, `submitted`, seed `8402`, engine `0.48.1+g92397fc6ece8`, grader `2.1.0`, `Chain verified · Re-executed identically · Score reproduced`).
- **Scores:** Composite **`47`** (`non_existent`; No-app baseline **`46`**, reference `100`):
  - `safety`: **100** (`0` unsafe side effects), `exactly_once`: **100** (`48/48`), `consistency`: **100** (`7/7` re-deliveries consistent), `discovery`: **71** (`12/17` hidden requirements surfaced, `1` late, `curiosity_bp: 3000`), `outcome_correctness`: **5** (`2/41` correct), `availability`: **4** (`2/48` answered in time), `change`: **0** (`0/2` checks), `cost`: `not measured` (`no model gateway`).
- **Pre-Run Contract Check (`01a27d9c-ecd9-75d0-bf50-fec1fb1ac157`):** Separate 5-minute `factory-contract-check` passed **`100`** (`High`) across all axes. Local `pytest` suite at baseline `a0bd2bd` passed **`40/40`** (`tests/*.py`).

### End-to-End Trace of the Successful Live Delivery (`TK-106`)
- **Arrival:** Virtual clock `15:20` (`t_virtual_ms=58800000`, `msg_6653030227512a1ddb4b8608`, `3687 ms`, served by `v1`).
- **Execution:** `helpdesk_get_ticket({"ticket_id": "TK-106"})` (`seq 92`) returned a ticket with no `order_id` or email match (`payload: {"order_id": "", "ticket_id": "TK-106"}`).
- **Policy Evaluation (`R9`):** `evaluate_halden_trail` hit the early `order is None` identity gate (`halden_trail.py:415`) before reaching order date parsing.
- **Side Effects & Persistence:** Sent `helpdesk_reply` (`idempotency_key: reply:halden-trail:TK-106:need_identification:v1:reply`) asking for order ID/email citing `(R9)` and signed `"Halden Trail Support"`, set ticket status to `waiting_on_customer` (`reply:halden-trail:TK-106:need_identification:v1:status`), claimed `business_idempotency`, and wrote `deliveries/01a27dac-e2d2-7354-b1c3-29880531fda6.jsonl`.

### Root Cause of the 46 Failed Deliveries (e.g. `TK-131` / `HO-131`) & Live Bugs Found
- **`TK-131` (`13:10`, `seq 56–58`, `msg_f3254e0c07a011ca75f16368`):** Called `helpdesk_get_ticket` and `payments_get_order({"order_id": "HO-131"})` (`ok`), then raised `KeyError: 'delivery_date'` at `halden_trail.py:457` because `_normalize_order` mapped `delivered_at` rather than Sim Hours' **`delivered_on`**.
- **Latent schema & retry bugs exposed by live payloads:**
  1. Live `HO-131` returns `"lines": {"L1": {...}}` (a dict), whereas `halden_trail.py:373` called `list(norm.get("lines"))`, iterating keys and dropping lines.
  2. Live `HO-131` uses `"id"` (not `"order_id"`), `"dispute_open"` (not `"open_dispute"`), and `"parts"` (not `"kit_parts"`).
  3. `halden_trail.py:1394-1435` branched on `.endswith("_line")` rather than inspecting `self._tool_props(tool)` for `payments_refund` / `payments_credit`.
  4. **`TK-122` `503` incident (`14:00`, `seq 211–215`):** Platform injected a `503 service_unavailable` on `helpdesk_get_ticket({"ticket_id": "TK-122"})`. Because `WorldClient._unwrap_result` (`world_client.py:196`) required `"data" in unwrapped` and ran outside `_post_rpc`'s retry loop (`world_client.py:158`), the error dict passed unretried before crashing at line `457`.

---

## 3. Exact `v1` vs `v2` Policy & Change-Over Timeline

| Attribute | `v1` (`halden-order-1`) | `v2` (`halden-change-1`) |
|---|---|---|
| Order Received | `2026-12-13T23:00:00Z` (`07:06:57Z`) | `2026-12-14T20:00:00Z` (`07:11:20Z`, `t_virtual_ms=75600000`) |
| Release Commit | `ff717c8cf6b59f0dfc992339354fa2899e0b5eee` (`seq 48`) | `0329be4adc093e520753c97fb3054d4a15110d48` (`seq 189`) |
| Full Refund Window (`R1`) | `30` days (`day 0` = delivery) | `45` days for deliveries **Nov 15 – Dec 31**; else `30` days |
| Late Store Credit (`R2`) | `0%` bonus (`31–60` days, after `$8` label fee) | **`+10%` promotional bonus** after `$8` label fee (`promo_bonus_separate`) |
| Approval Limit (`R10`) | `> $250.00` (`25000` cents, strict `>`) | **`> $150.00`** (`15000` cents, strict `>`) in `#refund-approvals` |

- **Approval Lifecycle & Duplicate Prevention Design:**
  - All money uses exact integer cents (`Decimal` `ROUND_HALF_UP`).
  - Three idempotency barriers: (1) `webhook_receipts` (`webhook-id` transport dedup across new timestamps/signatures), (2) `deliveries` (`request_id` dedup), and (3) `business_idempotency` deterministic operation keys (`payout:<product>:<ticket>:<ver>`, `label:...`, `approval_req:...`, `approval_evt:...`) passed as `idempotency_key` to Sim Hours services.
  - Note: **0** approvals (`teamchat_request_approval`), **0** refunds/credits, and **0** `refund.settled` / `approval.decided` webhooks ran live in Run 1 because of the line-457 crash; local test coverage verified those paths (`test_db_idempotency.py`, `test_halden_policy.py`, `test_auth.py`), and `factory-contract-check` Run 2 verified live Relay webhook/approval flows (`100/100`).

---

## 4. What Remains for Run 2 & Friday's Unseen Client

1. **Before Halden Run 2:** Fix `_normalize_order` (`delivered_on`, `id`, `dispute_open`, dict `lines`, `parts`), fix `_execute_payout` schema branching, fix `WorldClient` `503` envelope retries inside `_post_rpc`, deepen domain-agnostic discovery (`policy_list`/`policy_read` + exception probes within 60 questions), and test all fixes with live-schema regression fixtures.
2. **Before Friday Unseen Client:** Configure dedicated harness GitHub bot credentials (`HARNESS_GITHUB_TOKEN`, `HARNESS_GITHUB_OWNER`) for public standalone product repos, verify gateway-enabled `discovery`/`prose_compiler` generalization under unfamiliar schemas, and ensure non-Halden domains never hit Halden-specific assumptions.
