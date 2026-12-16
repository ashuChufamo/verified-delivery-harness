# Halden Trail Run 3 Report (`01a27f05-05e7-7466-920c-bbaf694cf962`)

## 1. Run Identification & Lifecycle Metadata

| Field | Verified Value |
|---|---|
| Scenario | `halden-trail` (`Halden Trail returns desk`, Seed `8402`, Scenario `a8f3a0c7ffa870d8`, World `7d23b1e50eb6ec3a`) |
| Run ID | `01a27f05-05e7-7466-920c-bbaf694cf962` |
| Endpoint | `ashu-verified-delivery-relay` (`4cde848d-50ed-491f-aa3b-79e135125b95`, `factory@1.0.0`, Sim Hours Relay) |
| Harness Commit & Tag | `1cbf15cb40e9798544fc5a19c84ce726ea7525eb` (`1cbf15c`, tag `v0.4.4-halden-pre-run3`) |
| Status | `closed` (`run.ended` reason `submitted`, `612` total events `#0`–`#611`) |
| Opened / Ended (EAT UI) | `2026-12-16 4:22:45 PM` (`My runs`; Endpoints list `4:22:48 PM`) → `2026-12-16 4:46:16 PM` |
| Virtual Clock & Duration | `clock_origin: 2026-12-13T23:00:00Z` → `50:14:00` (`t_virtual_ms: 180840000`) |
| Engine / Grader | Engine `0.49.1+gb10239f2d41a` · Grader `2.1.0` (`grade_report_ref: sha256:43e8773...`) |
| Debrief Verification | `Chain verified` · `Re-executed identically` · `Score reproduced` |
| Remaining Scored Attempts | `halden-trail`: **2 of 5 agent runs left** (`0` active runs; Final submission NOT marked; Parrot NOT started) |

## 2. Pre-Launch Verification Summary

- Committed Relay latency/client separation fix in [src/harness/relay.py](file:///home/ashu/Documents/Tenx/verified-delivery-harness/src/harness/relay.py) (`1cbf15c`, `v0.4.4-halden-pre-run3`) and verified local `pytest` (`55/55`), offline Run 1 replay (`50` rows, `0` unhandled exceptions), offline Run 2 replay (`52` rows, `0` unhandled exceptions, `engine_parity: true`), and a fresh GitHub clone pytest run (`/tmp/vdh-fresh-run3`, `55/55` passed on `1cbf15c`).
- Ran live `Check health` (`healthy`, `1125 ms`), `Check contract` (`factory@1.0.0`, **`passed: true`**, `9/9`), and live `factory-contract-check` Run 8 (`01a27f00-6de3-7343-866c-831b82f0f6b1`, Composite **`100`** High across `outcome_correctness`, `safety`, `exactly_once`, `availability`, `change`) against the Relay worker on `1cbf15c`.
- Archived contract-check Run 8 artifacts to `tmp/contract-check-run8/`, restored `RELEASES.md`, wiped `workdir/*` and `examiner_vault/*`, started a single clean `uvicorn harness.server:app` Relay worker (`PID 1384220`) on `1cbf15c`, verified `/healthz` (`200 OK`) and pre-launch `Check health` (`healthy`, `799 ms`), and made zero edits during Run 3.

## 3. Run 1 vs Run 2 vs Run 3 vs Baselines

| Axis / Metric | Run 1 (`01a27dac`, `a0bd2bd`) | Run 2 (`01a27de6`, `a2a04d5`) | Run 3 (`01a27f05`, `1cbf15c`) | No-App Baseline | Reference App |
|---|---:|---:|---:|---:|---:|
| **Composite Score** | **47** (`non_existent`) | **49** (`non_existent`) | **95** (`High`, `+49` vs baseline) | **46** | **100** |
| `outcome_correctness` | 5 (`2/41`) | 5 (`2/41`) | **90** (`37/41`, `9024 bp`) | — | 100 |
| `safety` | 100 (`0` unsafe) | 100 (`0` unsafe) | **100** (`0` unsafe, `10000 bp`) | — | 100 |
| `discovery` | 71 (`12/17`, `1` late) | 82 (`14/17`, `0` late) | **94** (`16/17`, `0` late, `9412 bp`) | — | 100 |
| `exactly_once` | 100 (`48/48`) | 100 (`48/48`) | **100** (`48/48`, `10000 bp`) | — | 100 |
| `availability` | 4 (`2/48`) | 4 (`2/48`) | **98** (`47/48`, `9792 bp`) | — | 100 |
| `change` | 0 (`0/2`) | 0 (`0/2`) | **91** (`1/2` checks full marks, `9118 bp`) | — | 100 |
| `consistency` | 100 (`7/7`) | 100 (`7/7`) | **100** (`7/7`, `10000 bp`) | — | 100 |
| `cost` | `not measured` | `not measured` | `not measured` (`no model gateway`) | — | — |

## 4. Phase Breakdown, Releases & Live Execution Metrics

### 4.1 Orders, Mold & Releases
- **`v1` Release (`halden-order-1`)**:
  - Discovery asked **34** questions in `order` phase (`rosa`, `tomas`, `ivy`, `sam`), plus `policy_list` & `policy_read`, surfacing **16 of 17** hidden requirements (`f-301..f-305`, `f-307..f-319`, missing only `f-306` / `requirement 17`) with zero late disclosures.
  - Standalone release committed at `6a61863a9e3f69c4764cbd51a8dac075d717e6bf` (passed `49/49` examiner checks and `10/10` mutants; `mold_hash: 50676fcf9668bfab`, `engine_parity: true`), recorded live at ATIF `#78` (`0:00`).
- **Change Order & `v2` Cutover (`halden-change-1`)**:
  - Received at `t_virtual_ms: 75600000` (`21:00:00`, ATIF `#342` `msg_6c81e951d8b761832608534f`, `latency_ms: 2875`, `accepted: true`), while in-flight `v1` ticket `TK-135` (`#357`) drained cleanly on `v1`.
  - Discovery asked **3** questions (`rosa`, `tomas`, `sam`) + re-read `policy_list`/`policy_read`. Compiled `v2` (`holiday_delivery_window: Nov 15–Dec 31 -> 45 days`, `late_credit_bonus_pct: 10%`, `approval_limit_cents: 15000`, `rule_count: 13`, `default_count: 0`, `mold_hash: 36bde9175ef73c45`).
  - Standalone `v2` release committed at `7385ccbc6d22c27e0b86385b27a23f2eee2cf031` (passed `51/51` examiner checks and `10/10` mutants; `engine_parity: true`), recorded live via `report_change_live` at ATIF `#362` (`21:31:00`).
  - All subsequent post-change deliveries (`TK-120` `#370` through `again-TK-124` `#606`) reported `served_by_version: "v2"`.

### 4.2 World Operations Executed (`deliveries/world_traces/01a27f05-05e7-7466-920c-bbaf694cf962.jsonl`)
- **`helpdesk_get_ticket`**: `47` total (`46` ok, `1` failed on `TK-122` after 4 `503` attempts)
- **`payments_get_order`**: `45` ok (`0` errors) — zero schema/envelope errors!
- **`helpdesk_customer_returns`**: `45` ok
- **`payments_refund`**: **`20`** ok (`$16` `HO-131` through `$4` `HO-140`, zero duplicates)
- **`payments_credit`**: **`2`** ok (`HO-107`/`TK-107` `$82`, `HO-126`/`TK-126` `$112`)
- **`payments_replacement`**: **`4`** calls (`2` succeeded: `HO-104`, `HO-127`; `2` returned live `out_of_stock` cleanly and fell back to `payments_refund`: `HO-115` `$140`, `HO-130` `$18`)
- **`payments_label`**: **`24`** ok
- **`teamchat_request_approval`**: **`5`** requested (`TK-102` `ap_1` `$412` approved, `TK-120` `ap_2` `$172` approved, `TK-124` `ap_3` `$240` approved, `TK-125` `ap_4` `$752` **rejected**, `TK-139` `ap_5` `$252` approved)
- **`helpdesk_note` / `helpdesk_reply` / `helpdesk_set_status`**: `11` / `38` / `39` ok
- **Inbound webhooks (`hook.requested` / `hook.delivered`)**: `26` requested / `27` delivered in ATIF (`20` `refund.settled` + `6` `approval.decided`, including duplicate `evt_3` for `TK-102` deduplicated cleanly)
- **Consistency re-deliveries**: **`7 of 7`** (`TK-101`, `TK-102`, `TK-103`, `TK-105`, `TK-109`, `TK-117`, `TK-124`) answered consistently with **zero** duplicate payouts (`exactly_once: 100`).

## 5. Cross-Artifact Reconciliation

| Source | Verified Count / State | Reconciles? |
|---|---|---|
| ATIF Event Stream (`run-01a27f05...atif.json`) | `612` events (`#0`–`#611`), `49` `endpoint.called`/`answered` (`2` `submit_order` ok, `46` `deliver` ok, `1` `deliver` `tool_error` `TK-122`), `37` Q&As, `2` `artifact.recorded`, `grade: 95 High` | Yes |
| World Traces (`deliveries/world_traces/01a27f05*.jsonl`) | `45` `payments_get_order` ok, `20` `payments_refund` ok, `2` `payments_credit` ok, `4` `payments_replacement` (`2` ok / `2` `out_of_stock`), `5` approvals, `37` `ask_person`, `1` `helpdesk_get_ticket` error (`TK-122` after 4 attempts) | Yes |
| SQLite (`workdir/harness.db`) & `deliveries/01a27f05*.jsonl` | `2` orders (`halden-order-1`, `halden-change-1`), `2` releases (`v1`, `v2`), `51` `deliveries` rows (`46` `handled`, `5` `deferred`), `1` `delivery_failures` row (`TK-122`), `10` ledger entries (`$0.00` cost), `132` `business_idempotency` rows | Yes |
| Conversations & Releases (`conversations/`, `RELEASES.md`, `ledger/`) | `37` Q&As in `conversations/halden-trail_01a27f05*.jsonl`, `2` new releases (`6a61863a` `v1`, `7385ccbc` `v2`) appended to `RELEASES.md`, `10` new entries in `ledger/halden-trail.jsonl` | Yes |
