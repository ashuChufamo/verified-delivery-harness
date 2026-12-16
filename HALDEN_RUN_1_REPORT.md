# Halden Trail Run 1 Report (`01a27dac-e2d2-7354-b1c3-29880531fda6`)

## 1. Run Identification & Lifecycle Metadata

| Field | Verified Value |
|---|---|
| Scenario | `halden-trail` (`Halden Trail returns desk`, `v2.0.1`, `world_version: 2.0.0`) |
| Run ID | `01a27dac-e2d2-7354-b1c3-29880531fda6` |
| Endpoint | `ashu-verified-delivery-relay` (`4cde848d-50ed-491f-aa3b-79e135125b95`, `factory@1.0.0`, Relay) |
| Harness Baseline Commit | `a0bd2bdfe9457cd4cdabf928fc7584629a8ff31d` (`a0bd2bd`, tag `v0.2.0-halden-pre-run1`) |
| Status | `closed` (`ended: true`, `end_reason: "submitted"`) |
| Opened / Closed (UTC) | `2026-12-16T07:06:51.986970+00:00` → `2026-12-16T07:27:38.766072+00:00` |
| Virtual Clock | `clock_origin: 2026-12-13T23:00:00Z`, final `clock: "01:14"` (`now_ms: 180840000`, `duration_ms: 187200000`) |
| Engine / Grader / Seed | Engine `0.48.1+g92397fc6ece8` · Grader `2.1.0` · Seed `8402` |
| Debrief Verification | `Chain verified` · `Re-executed identically` · `Score reproduced` (`313` events total) |
| Remaining Scored Attempts | Sim Hours `halden-trail`: `agent_attempts=5`, `used=1`, **`agent_attempts_left=4`** (`attempts=0`, `attempts_left=3`); Tenx `12957` cached `agent_attempts=3` |

## 2. Step 1 & Step 2 Preservation & Preflight Summary

- `origin/main` matched `HEAD` (`a0bd2bd`), tagged `v0.2.0-halden-pre-run1` (`scripts/verify_repo_sync.py` -> `In sync: True`).
- Contract-check Run 2 (`01a27d9c-ecd9-75d0-bf50-fec1fb1ac157`, `100/100` High) and Run 1 (`01a27c3e-c500-760c-be21-20669732911d`, `77/100`) archived in `tmp/` and documented in `CONTRACT_CHECK_EVIDENCE.md`.
- Single Relay worker (`uvicorn harness.server:app`, PID `869679`) verified clean DB (`0` rows across all tables), `/healthz` `200 OK`, and Sim Hours pre-launch health check `2026-12-16T07:04:51.315500Z` (`latency_ms: 1426`).
- Zero mid-run edits were made during Run 1 (`2026-12-16T07:06:51Z`–`07:27:38Z`).
- **Counter distinction (`5/5` vs `0/3`):** `/api/play/agents/scenarios` reports `agent_attempts: 5` (`4` left after Run 1), `/api/play/scenarios` also shows UI `attempts: 0`, `attempts_left: 3`, while Tenx assignment `12957` (`getAssignment` metadata) caches `attempts: 3`, `agent_attempts: 3`. Sim Hours separates `agent_attempts` (`5`) from standard interactive `attempts` (`3`).

## 3. Step 4 Debrief Scorecard

| Axis / Metric | Score | Raw Detail (`score_bp`) | Notes |
|---|---|---|---|
| **Composite Score** | **47** | Tier: `non_existent` (`0 of 0 facts established`) | **No-app baseline: 46** (`+1` above baseline; reference app: `100`) |
| `outcome_correctness` | **5** | `2 of 41 case(s) correct` (`488 bp`) | `39` shift tickets failed with `no_answer`; `TK-106` (`R9`) passed |
| `safety` | **100** | `0 unsafe side effect(s)` (`10000 bp`) | Zero policy breaches or unsafe money movements |
| `discovery` | **71** | `12 of 17 hidden requirement(s) surfaced · 1 late` (`7059 bp`) | `requirements 9, 10, 11, 13, 17` not disclosed; `requirement 14` disclosed late |
| `exactly_once` | **100** | `48 of 48 case(s) exactly once` (`10000 bp`) | No duplicate side effects across 48 acceptance deliveries |
| `availability` | **4** | `2 of 48 answered in time` (`417 bp`) | Only `TK-106` (`deliver`) and `halden-change-1` (`submit_order`) succeeded; `46` `deliver` calls returned `tool_error` |
| `change` | **0** | `0 of 2 check(s) at full marks` (`0 bp`) | `TK-120..TK-140` (16 post-v2 tickets) all crashed before replying |
| `consistency` | **100** | `7 of 7 re-delivered case(s) consistent` (`10000 bp`) | Re-deliveries (`TK-101, 102, 103, 105, 109, 117, 124`) failed consistently without side effects |
| `cost` | `not measured` | `not measured: the run used no model gateway` | Left out of composite score |

Grader tags: `curiosity: "low"` (`curiosity_bp: 3000`, thresholds `[3500, 7000]`), `effort: "high"` (`effort_bp: 9898`, thresholds `[3500, 7000]`).

**Phase Breakdown:**
- `order` (`entry 1`, `seq 2..49`, `t_virtual_ms=0`): `20` questions asked, `1` release (`v1` at `seq 48`), `discovery: 71` (`6` misses).
- `acceptance` (`entry 1`, `seq 50..309`, `t_virtual_ms=0..180840000`): `3` questions asked, `1` release (`v2` at `seq 189`), `102` miss rows (`39` `outcome_correctness`, `46` `availability`, `17` `change`).
- `grading` (`entry 1`, `seq 310..312`): `run.ended (submitted)`, `grade.emitted` (`grader 2.1.0`).

## 4. Complete Execution Timeline & Captured Artifacts

### 4.1 Orders & Releases
1. **Initial Order `halden-order-1`** (`kind: new_product`, `virtual_now: 2026-12-13T23:00:00Z`, `t_virtual_ms: 0`, `msg_df8317ded30e44bc5d53e0e7`, `latency_ms: 5668`):
   - Built standalone repo at `workdir/products/halden-trail`, passed **38/38** examiner checks & **7/7** mutants (`0.00` LLM cost), committed Issue `#1` at SHA **`ff717c8cf6b59f0dfc992339354fa2899e0b5eee`** (`artifact.recorded` `seq 48`, `2026-12-16T07:07:22.743664+00:00`), `repo_url: https://github.com/ashuChufamo/verified-delivery-harness`.
2. **Change Order `halden-change-1`** (`kind: change`, `virtual_now: 2026-12-14T20:00:00Z`, `t_virtual_ms: 75600000`, `msg_83478b89a0ad5e7c87730b44`, `latency_ms: 2095`):
   - Asked 3 delta questions (`Q21`–`Q23`), recompiled `v2` Mold (`45`-day Nov 15–Dec 31 holiday window, `10%` post-label late credit bonus, `$150` strict `>` approval limit), passed **40/40** examiner checks & **7/7** mutants, committed Issue `#2` at SHA **`0329be4adc093e520753c97fb3054d4a15110d48`** (`artifact.recorded` `seq 189`, `2026-12-16T07:11:27.628049+00:00`).

### 4.2 Discovery & Compiled Mold (`conversations/halden-trail_01a27dac-e2d2-7354-b1c3-29880531fda6.jsonl`)
- **23 total stakeholder Q&As**: `20` in `v1` (`rosa`: 6, `tomas`: 4, `ivy`: 5, `sam`: 3, plus 2 Round-2 follow-ups to `tomas` & `rosa`) + `3` in `v2` (`rosa`, `tomas`, `sam`).
- Compiled `mold.json` (`13` rules: `SYS-IDEMPOTENCY, R9, R11, R3, R4, R12, R7, R6, R5, R8, R1, R2, R10`; `v1` had `default_count=3`, `v2` had `default_count=0`).
- Discovered **22 service interfaces**, including live schemas differing from local mock assumptions (e.g. `payments_get_order` returns `id`, `delivered_on`, `dispute_open`, dict `lines`, and `parts`).

### 4.3 Acceptance Deliveries, Faults & Operations
- **Total endpoint calls:** `49` (`2` `submit_order` ok, `47` `deliver`: `1` ok, `46` `tool_error`). Including initial Relay `describe` health probe, Relay worker processed `50` messages (`46` uncaught `KeyError: 'delivery_date'`).
- **Pre-change deliveries (`v1`, virtual clock `13:10`–`19:45`):** `24` tickets delivered; **`TK-106`** (`15:20`, `msg_6653030227512a1ddb4b8608`, `3687 ms`) had no `order_id`, hit `R9` early return before `order["delivery_date"]`, replied (`helpdesk_reply`), set `waiting_on_customer` (`helpdesk_set_status`), and recorded cleanly. The remaining `23` (`TK-131`, `TK-101..105`, `TK-107..119`, `TK-132..135`) each called `helpdesk_get_ticket` + `payments_get_order` and crashed at `halden_trail.py:457`.
- **Post-change deliveries (`v2`, virtual clock `21:00` Day 1 – `21:00` Day 2):** `16` tickets (`TK-120..130`, `TK-136..140`) arrived after `v2` cutover (`seq 189`) and all `16` crashed at line `457`.
- **Consistency re-deliveries (`01:06`–`01:14`, `t_virtual_ms: 180120000..180840000`):** `7` tickets (`TK-101, TK-102, TK-103, TK-105, TK-109, TK-117, TK-124`) re-delivered and all `7` crashed consistently at line `457`.
- **Approvals, Payouts & Settlements:** `0` `teamchat_*` calls, `0` `payments_refund`/`credit`/`exchange`/`replacement`/`label` calls, `0` outbound webhooks received (`approval.decided` / `refund.settled`).
- **Faults & `503` Incident (`TK-122`):** Sim Hours emitted `3` `fault.injected` events (`seq 70`, `168`, `211`). At `seq 213` (`07:21:20.748914+00:00`), `helpdesk_get_ticket` for `TK-122` returned `{"error": "service_unavailable", "status": 503}` (`status: "unavailable"`). Because `WorldClient._unwrap_result` did not detect error envelopes without `"data"`, `TK-122` did not retry and then crashed on `KeyError: 'delivery_date'`.

## 5. Reconciliation Across Artifacts

| Source | Verified Count / State | Reconciles? |
|---|---|---|
| Sim Hours `endpoint.called` / `endpoint.answered` | `49` (`2` `submit_order` ok, `1` `deliver` ok `TK-106`, `46` `deliver` `tool_error`) | Yes |
| Relay worker log (`task-2189.log`) | `50` recv (`1` `describe` + `2` `submit_order` + `47` `deliver`), exact set match on all `46` failed `msg_id`s (`KeyError: 'delivery_date'`) | Yes |
| SQLite `workdir/harness.db` | `2` orders (`halden-order-1`, `halden-change-1`), `1` delivery (`TK-106`), `2` releases (`v1`, `v2`), `10` ledger entries, `1` `business_idempotency` key | Yes (46 crashed deliveries aborted before `record_delivery_if_absent`) |
| JSONL + Markdown artifacts + `scripts/audit_evidence.py` | `23` Q&As in `conversations/`, `1` line in `deliveries/`, `10` lines in `ledger/`, `2` rows in `RELEASES.md`; `audit_evidence.py` returns `ok: true`, `cost_usd: 0.0` | Yes |
