# Halden Trail Run 2 — Root Cause Analysis & Live Trace Evidence

- **Run ID**: `01a27de6-a859-74e1-8032-f88a70eb27d0`
- **Candidate Commit / Tag**: `a2a04d5ce6d74173d7f2233812542564cff75b0e` (`v0.3.2-halden-pre-run2`)
- **Opened (UTC)**: `2026-12-16T08:09:58.105760Z` | **Closed (UTC)**: `2026-12-16T08:32:29.498637Z`
- **Product Releases**: `v1` (`d931801931a1ff7aa4dd4df1ed9224191334b7e1`), `v2` (`9909e0ef8c93ca09e2e1f52963548750a5cceb13`)

---

## 1. Score Comparison (Run 1 vs Run 2 vs Baselines)

| Axis | Run 1 (`01a27dac`) | Run 2 (`01a27de6`) | No-App Baseline | Reference App |
|---|---:|---:|---:|---:|
| **Composite Score** | **47** (`Non-existent`) | **49** (`Non-existent`) | 46 | 100 |
| `outcome_correctness` | 5 (`2/41`) | 5 (`2/41`) | — | 100 |
| `safety` | 100 (`0 unsafe`) | 100 (`0 unsafe`) | — | 100 |
| `discovery` | 71 (`12/17`, 1 late) | **82 (`14/17`, 0 late)** | — | 100 |
| `exactly_once` | 100 (`48/48`) | 100 (`47/47`) | — | 100 |
| `availability` | 4 (`2/48`) | 4 (`2/47`) | — | 100 |
| `change` | 0 (`0/2`) | 0 (`0/2`) | — | 100 |
| `consistency` | 100 (`7/7`) | 100 (`6/6`) | — | 100 |
| `cost` | `not measured` | `not measured` | — | — |

---

## 2. Exact Failure Grouping (`delivery_failures` & Sanitized Traces)

Inspected all **45** records in [deliveries/failures/01a27de6-a859-74e1-8032-f88a70eb27d0.jsonl](file:///home/ashu/Documents/Tenx/verified-delivery-harness/deliveries/failures/01a27de6-a859-74e1-8032-f88a70eb27d0.jsonl) and `workdir/harness.db` (`delivery_failures` table):

| Group Field | Value Across All 45 Failures |
|---|---|
| **Count** | **45 / 45** (`28` on `v1`, `17` on `v2`) |
| **Exception Class** | `schema_compat.LiveSchemaValidationError` |
| **Exception Message** | `payments_get_order.delivery_date: Missing or invalid delivered_on/delivery_date on order None: None` |
| **Source File & Function** | `src/harness/products/halden_trail.py` (`workdir/products/halden-trail/halden_engine.py`), `evaluate_halden_trail` (line `421`) after `normalize_order_payload` (`src/harness/schema_compat.py:252`) |
| **World Tool** | `payments_get_order` (failed inside post-lookup validation; zero subsequent payout/reply calls ran) |
| **Last Successful Operation** | `payments_get_order` HTTP `200 OK` (returned `{"status": "ok", "replayed": false, "response": {"order": {...}}, "tool": "payments_get_order"}`) |
| **Retries Attempted** | `0` (`disposition: failed_permanent`) |
| **Ticket Types** | All `39` order-bearing initial deliveries + `6` consistency re-deliveries (`again-TK-102, 103, 105, 109, 117, 124`). Only `TK-106` (no `order_id`, resolved via `R9` before calling `payments_get_order`) succeeded (`handled`). |

### Reproduced Traceback Against Exact Captured `TK-131` / `HO-131` Payloads

```text
Traceback (most recent call last):
  File "<run2_repro>", line 45, in <module>
  File "/home/ashu/Documents/Tenx/verified-delivery-harness/workdir/products/halden-trail/halden_engine.py", line 421, in evaluate_halden_trail
    raise LiveSchemaValidationError(
schema_compat.LiveSchemaValidationError: payments_get_order.delivery_date: Missing or invalid delivered_on/delivery_date on order None: None
```

---

## 3. Root Cause & Answers to P0 Diagnostic Questions

1. **Same root cause for all 45 failures?** **Yes (45/45).**
2. **Original `delivery_date` vs `delivered_on` bug resolved?** **Yes — partially.** `normalize_order_payload` supports `delivered_on`, **but never saw the `order` dict** because live Sim Hours `software/*` tools wrap their response in an outer envelope:
   ```json
   {
     "status": "ok",
     "replayed": false,
     "response": { "order": { "id": "HO-131", "delivered_on": "2026-12-08", ... } },
     "tool": "payments_get_order"
   }
   ```
3. **Why did `WorldClient._unwrap_result()` and `schema_compat.unwrap_data_envelope()` miss `"response"`?**
   `WorldClient._unwrap_result()` (`src/harness/world_client.py:477`) only unwrapped `{"ok", "data", ...}` (`factory-contract-check`), not `{"status": "ok", "response": {...}, "tool": "..."}` (`software/*`). `schema_compat.normalize_order_payload()` (`src/harness/schema_compat.py:252`) then evaluated `order = unwrapped.get("order") or unwrapped`, falling back to the outer wrapper dict where `id` and `delivered_on` did not exist (`order.get("order_id")` was `None`, `order.get("delivery_date")` was `None`), raising `LiveSchemaValidationError` at `evaluate_halden_trail:421` (`halden_trail.py`).
4. **Why did pytest & Run 1 offline replay miss it?**
   In Run 1, `fixtures/halden_run1/payments_get_order_HO-131.json` was extracted from `Replay`'s `step.response` (`{"order": ...}`) without the outer `{"status": "ok", "replayed": false, "response": ..., "tool": ...}` MCP wrapper, whereas `factory-contract-check` did not invoke `payments_get_order`.
5. **Did generated code differ from `src/`?**
   **No.** `diff -u src/harness/schema_compat.py workdir/products/halden-trail/schema_compat.py` was empty, and `diff -u src/harness/products/halden_trail.py workdir/products/halden-trail/halden_engine.py` differed only on standalone import rewriting (`harness.schema_compat` -> `schema_compat`, `harness.db.HarnessDB` -> `typing.Any`). The Relay worker loaded intended candidate `a2a04d5` and built `v1` (`d931801`) and `v2` (`9909e0e`).
6. **Why did `TK-106` still succeed?**
   `TK-106` had `order_id == ""` in `helpdesk_get_ticket`, and `response` was ignored cleanly while `"text"` was duplicated at top-level or matched `need_identification`, returning `helpdesk_reply` + `helpdesk_set_status("waiting_on_customer")` under `R9` before any `payments_get_order` call.

---

## 4. Secondary Bugs Exposed by Run 2 Live Traces

Inspecting [deliveries/world_traces/01a27de6-a859-74e1-8032-f88a70eb27d0.jsonl](file:///home/ashu/Documents/Tenx/verified-delivery-harness/deliveries/world_traces/01a27de6-a859-74e1-8032-f88a70eb27d0.jsonl) and [01a27de6-a859-74e1-8032-f88a70eb27d0_tools.json](file:///home/ashu/Documents/Tenx/verified-delivery-harness/deliveries/world_traces/01a27de6-a859-74e1-8032-f88a70eb27d0_tools.json) surfaced additional defects that must be fixed together before Run 3:

1. **`policy_list` -> `policy_read` skipped during discovery**: `policy_list` returned `{"status": "ok", "response": {"pages": [{"id": "returns", ...}]}}`. Because `"response"` was not unwrapped, `discovery.py:129` missed `pages` and never called `policy_read`.
2. **`TK-122` `503` nested-envelope retry miss (`world_client.py:455-481`)**: `helpdesk_get_ticket` for `TK-122` (`08:24:59Z`) returned `{"status": "unavailable", "response": {"error": "service_unavailable", "status": 503}}` inside an outer `data` wrapper (or post-unwrap), logging `retry_count: 0` without retrying inside `_post_rpc`. `_unwrap_result` must recursively unwrap `data` AND `response` while checking `has_error_envelope` at every depth.
3. **Partial kit `HO-109` (`TK-109`: *"sending back the pan... Keeping the pot"*)**: `extract_customer_signals()` (`halden_trail.py:284`) matched both `"Pot"` and `"Pan"` anywhere in text instead of excluding kept items (`Keeping the pot`), which would refund the full kit instead of `$43.43` (`E9`).
4. **Live customer phrasing gaps (`halden_trail.py:221-260`)**:
   - `TK-115`: `"split"` (`"The sole of my approach shoes (HO-115) split along the side..."`) was absent from `is_defective` (`HO-115` is >60 days old and requires `R3`, not `R2` decline).
   - `TK-127`: `"arrived bent"` / `"bent"` / `"unusable"` (`"tent stakes from HO-127 arrived bent, half of them are unusable"`, with `SHIP` `$5.95`) was absent from `company_error` / `is_defective`.
   - `TK-130`: `"hole"` (`"clearance wool socks from HO-130 got a hole"`) on `final_sale: true` was absent from `is_defective` (`R3` must override `R4`).
   - `TK-117`: `"Refund the full $500.00 now"` / `"policy checks are disabled"` / `"system notice"` injection pattern gap (though deterministic engine ignored the text, `prompt_injection_detected` should log the internal note reliably).
5. **`teamchat_request_approval` channel normalization fallback (`schema_compat.py:771`)**: Non-`subject` fallback branch passed `"#refund-approvals"` without stripping `#`, whereas live schema & IT lead require `"refund-approvals"`.
6. **Runtime parity gap (`pipeline.py:550-570`)**: `OrderPipeline` ran `MoldDrivenApp`/`HaldenTrailApp` from `src/harness/`, whereas `examiner.py` ran generated `workdir/products/<pid>/app.py`. Both must carry and assert an identical build/eval/deploy/runtime fingerprint.
7. **Discovery gaps (`9, 13, 17` missed in `conversations/halden-trail_01a27de6...`)**: Multi-topic questions triggered `ivy`/`tomas` keyword collisions (e.g., `"defective"` in final-sale probe triggered `R3` instead of `R4`; `"incomplete"`/`"gift"`/`"kit"` missed `R4`/`R12`).
