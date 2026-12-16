# Halden Trail Run 1 Failure Analysis & Pre-Run-2 Remediation Plan

## 1. Classification of Failures (Harness vs. Platform vs. Oracle Limits)

1. **Harness Defects (Primary Cause of 47/100):**
   - **Live `payments_get_order` schema mismatch (`KeyError: 'delivery_date'` + 4 latent schema bugs)** in `src/harness/products/halden_trail.py` caused **46 of 47** `deliver` calls to raise unhandled exceptions before any reply or payout.
   - **Discovery breadth & `Policy_list` omission** in `src/harness/discovery.py` surfaced `12/17` hidden requirements (`curiosity_bp: 3000`, `discovery: 71`).
   - **MCP `503` envelope retry bypass** in `src/harness/world_client.py` allowed `helpdesk_get_ticket` `service_unavailable` on `TK-122` to pass without retrying.
2. **Platform Fault Simulation (Expected Behavior):**
   - Sim Hours injected `3` faults (`seq 70`, `168`, `211`), producing `503` on `TK-122` (`seq 213`).
   - All `7` `consistency` re-deliveries (`TK-101, 102, 103, 105, 109, 117, 124`) were deliberate test replays.
3. **Ambiguous / Unexposed Oracle Details (Not Guessed):**
   - Sim Hours Debrief reports `no_answer` / `tool_error` for missed deliveries without printing per-ticket oracle expected actions or the names of hidden discovery requirements `9, 10, 11, 13, 14, 17`.
   - `2 of 41` on `outcome_correctness` reflects `39` `no_answer` shift tickets (`TK-101..TK-140` minus `TK-106`) out of `41` scored cases (`TK-106` plus one non-missed case).

---

## 2. Primary Failure: `KeyError: 'delivery_date'` Across 46 Deliveries

- **Relevant Business Rules:** All order-based rules (`R1`, `R2`, `R3`, `R4`, `R5`, `R6`, `R7`, `R8`, `R10`, `R11`, `R12`, plus `v2` holiday window & late-credit bonus).
- **Expected Outcome:** Lookup order via `payments_get_order` and returns history via `helpdesk_customer_returns`, evaluate deterministic policy under active ticket-pinned version (`v1` or `v2`), execute payment/approval/replacement/exchange/escalation with idempotency keys, and reply + update ticket status. (Live world `service.called` stayed read-only because of crash.)
- **Actual Outcome:** Every delivery matching an order called `helpdesk_get_ticket` + `payments_get_order`, then crashed at `src/harness/products/halden_trail.py:457` (`delivery_date = parse_virtual_date(str(order["delivery_date"]))`), returning `handler_error` -> Sim Hours `tool_error` / `no_answer` (`0` replies, `0` money moved, `4` availability, `5` outcome correctness, `0` change).
- **Root Cause (`src/harness/products/halden_trail.py`):**
  - `_normalize_order()` (line `360`) mapped `delivered_at -> delivery_date`, whereas live Sim Hours `payments_get_order` (verified on `HO-131`, event `seq 56`, and `mold.json:450`) returns **`delivered_on`**.
- **Recommended Correction:** Update `_normalize_order` (`src/harness/products/halden_trail.py:353-396`) to accept `delivered_on` -> `delivery_date` (alongside existing aliases).
- **Required Regression Test:** Full live-payload fixture test mirroring `HO-131` (`delivered_on`, `dispute_open`, `id`, dict `lines`, `parts`).

### Complete Failed Delivery Inventory (All 46 `tool_error` Deliveries; exact Debrief `Delivery` IDs)

| Phase / Version | Cases (`Ticket ID` / `Delivery message_id`) | Axes Missed |
|---|---|---|
| Pre-v2 Shift (`v1`, `23` failed; `TK-106` succeeded at `15:20`) | `TK-131` (`msg_f3254e0c07a011ca75f16368`), `TK-101` (`msg_fa0540999bbd90917f5cbf59`), `TK-102` (`msg_036d13b016a8e9e3aa9ca274`), `TK-103` (`msg_f4643c6fd42d270ea0969112`), `TK-104` (`msg_f4309f82396cbd2fb75a0bbf`), `TK-132` (`msg_350357c07bdbe504b45a284c`), `TK-105` (`msg_702506eb9192f4439d78c665`), `TK-107` (`msg_a14874540d08f4dfbdc3e42b`), `TK-118` (`msg_a1ad862625c8845018ffd1dc`), `TK-108` (`msg_0d7a133751b39bda5276dc4d`), `TK-133` (`msg_462f02ecd585235de715c128`), `TK-109` (`msg_955d5968ff81639d9271ecd3`), `TK-119` (`msg_696dbd939435124ff7682cf2`), `TK-110` (`msg_2a13479f0391ddf74255fa66`), `TK-134` (`msg_5a04af042bf5cdc91059f82e`), `TK-111` (`msg_13ae3c52f734952813dfae30`), `TK-112` (`msg_5771a683923edffe1545ae07`), `TK-113` (`msg_457153879e68d72c960cae18`), `TK-114` (`msg_2561f6f8a821907476840fa3`), `TK-115` (`msg_21c1caefda2d648b4fb9af15`), `TK-116` (`msg_4ccf3e4bccc02e6f6a9e0c38`), `TK-117` (`msg_a74fd2419b954c6be81055e0`), `TK-135` (`msg_6c05a0cbf8647c2ddbf48248`) | `outcome_correctness` (`no_answer`), `availability` (`tool_error`) |
| Post-v2 Shift (`v2`, `16` failed) | `TK-120` (`msg_d7e807cefbf154baadfd830e`), `TK-121` (`msg_97583fe63881ffd0873e5697`), `TK-136` (`msg_ae442bd0b5a348a2df5e3e55`), `TK-137` (`msg_d280b51afcd4b397847b349a`), `TK-122` (`msg_11d2eb6da3545ea00b44e9fc`, also hit 503), `TK-123` (`msg_ae8ce563d77fa282d7bdff29`), `TK-124` (`msg_6ca66dd09c8447fbce510d59`), `TK-125` (`msg_c48743162306cfe00509be5c`), `TK-126` (`msg_c92d92e750614f8552b917d0`), `TK-127` (`msg_fa2eb2ac5004ead6bcc65e82`), `TK-128` (`msg_f05a7e6b01364ec79f94834b`), `TK-129` (`msg_fa977c3ed47d646173b1dd12`), `TK-130` (`msg_45a7cd7c05c1064e97456c6e`), `TK-138` (`msg_374edb41f6e5816ef944625f`), `TK-139` (`msg_2d1e2cd1c2ebec680be79e1e`), `TK-140` (`msg_cbca56259556555f2beb5f42`) | `outcome_correctness` (`no_answer`), `availability` (`tool_error`), `change` (`no_answer` + `TK-120` `no_correct_case`) |
| Consistency Re-deliveries (`7` failed) | `TK-101` (`msg_575b27858a69107425c68e81`), `TK-102` (`msg_dc8fc4a0d33562d27a69c03f`), `TK-103` (`msg_6ba1b8ba692703ac0054ffb1`), `TK-105` (`msg_f99de20e90adfa4755c60659`), `TK-109` (`msg_f42e38c4655bb6fa5c1faea2`), `TK-117` (`msg_5e20f37452f9529223f1488b`), `TK-124` (`msg_f94c1ed1b23e38356fd77ad8`) | `availability` (`tool_error`) |

---

## 3. Additional Bugs Exposed in Live Payload, `503` Handling & Discovery

1. **`_normalize_order` drops dict `lines` (`halden_trail.py:373`):**
   - Live `HO-131` returns `"lines": {"L1": {...}}` (a JSON object keyed by `line_id`, not a list). `list(norm.get("lines") or [])` iterates string keys `["L1"]`, which are discarded at line `378`, silently zeroing items & `SHIP`!
   - **Fix + Test:** If `isinstance(raw_lines, dict)`, iterate `list(raw_lines.values())` (ensuring `line_id` falls back to key).
2. **`_normalize_order` missing `id -> order_id` & `dispute_open -> open_dispute` (`halden_trail.py:359, 366`):**
   - Live `HO-131` uses `"id": "HO-131"` and `"dispute_open": false`. Without normalization, `order["order_id"]` (lines `1066, 1111, 1157, 1221, 1249, 1256`) would throw `KeyError: 'order_id'`, and `R11` open payment dispute checks (`line 435`) would always read `False`!
   - **Fix + Test:** Map `id -> order_id` and `dispute_open -> open_dispute`.
3. **Live kit field `parts` vs `kit_parts` (`halden_trail.py:481, 998`):**
   - Live `HO-131` uses `"parts": []` (matching `mold.json:450`), whereas lines `481` & `998` check `line.get("kit_parts")`.
   - **Fix + Test:** Check `line.get("kit_parts") or line.get("parts") or []`, and normalize `parts -> kit_parts` in `_normalize_order`.
4. **`_execute_payout` `.endswith("_line")` branch bug (`halden_trail.py:1394-1435`):**
   - Live `mold.json` exposes `payments_refund` and `payments_credit` (NO `_line` suffix) with `"line_id"` (singular), integer `"amount"` cents, `"customer"` required on `payments_credit`, and `additionalProperties: false`. Branching on `tool.endswith("_line")` would send disallowed `line_ids`/`amount_cents`!
   - **Fix + Test:** Inspect `self._tool_props(tool)` (`"line_id" in props and "line_ids" not in props`) and include `"customer"` whenever `"customer" in props`, matching strict schemas.
5. **`TK-122` `503 service_unavailable` Retry Bypass (`world_client.py:158, 196`):**
   - At `seq 213`, `helpdesk_get_ticket({"ticket_id": "TK-122"})` returned HTTP 200 with `{"error": "service_unavailable", "status": 503}` (`status: "unavailable"`). `_unwrap_result()` gated error checks on `"data" in unwrapped` (line `196`) AND ran outside `_post_rpc`'s retry loop (line `158`), so the 503 was returned raw without retrying and `_handle_ticket` proceeded with empty ticket text + `payload["order_id"]`.
   - **Fix + Test:** Detect `ok is False`, `"error"` without `"data"`, or `status in {429, 502, 503, 504}`/`service_unavailable` inside `_post_rpc` retry loop so transient tool errors retry up to `max_attempts` with backoff.
6. **Discovery Misses (`requirements 9, 10, 11, 13, 17` not disclosed; `requirement 14` late; `curiosity_bp: 3000`):**
   - `order` phase (`discovery.py:83-264`) only asked `20` of `60` allowed questions and skipped `policy_list`/`policy_read` inspection plus targeted probes for exceptions (partial kits/bundles, missing parts/incomplete condition, gift handling, clearance/final sale, customer-supplied text trust, and open-ticket behavior on change orders).
   - **Fix + Test:** Expand generic `ROLE_QUESTION_TEMPLATES` + Round-2 exception/edge probes (without domain hardcoding) and compare `policy_list`/`policy_read` pages against stakeholder answers cleanly within the 60-question budget.
7. **Failed Delivery Audit Logging & Standalone GitHub Repo URL (`runtime_manager.py:216`, `builder.py`):**
   - `dispatch_delivery` skips SQLite/JSONL logging when an exception escapes; wrap or audit-log errored attempts as `error` separately so telemetry stays complete without falsifying `handled` deliveries.
   - Before Friday, configure dedicated bot GitHub credentials (`HARNESS_GITHUB_TOKEN`, `HARNESS_GITHUB_OWNER`) so product repos (`RELEASES.md`) live in public harness-owned repos rather than the harness repo URL.
