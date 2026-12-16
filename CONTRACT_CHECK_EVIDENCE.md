# Live Sim Hours Contract Check Evidence (Redacted)

## 1. Registered Harness Endpoint
- **Name**: `ashu-verified-delivery-relay`
- **Endpoint ID**: `4cde848d-50ed-491f-aa3b-79e135125b95`
- **Contract**: `factory@1.0.0`
- **Transport**: `Relay` (`https://simhours.10academy.org/api/mcp/relay`, secret/key redacted in `.env`)
- **Note on HTTPS ngrok**: Initial HTTPS registration (`abf55562-35d3-4000-9653-f47cca21fc36`, disabled) confirmed Sim Hours could not reach `*.ngrok-free.app` (`endpoint_unreachable`, `http_status: null`, `latency_ms: null`), whereas local/public `/healthz` returned `200 OK` and signed Standard Webhooks `describe` succeeded locally. Switched cleanly to Sim Hours' official Relay transport.

## 2. Check Health & 9-Rule Contract Check (`factory@1.0.0`)
- **Health check**: `healthy` (`1321 ms`, `2026-12-16T00:24:38Z`)
- **Contract check (`2026-12-16T00:26:22.358462+00:00`)**: **`passed: true` (`9/9`)**
  - `health` (`describe`): `pass`
  - `answers` (`submit_order`, `describe`, `order_status`, `deliver`): `pass` (4/4)
  - `idempotent` (`submit_order`, `deliver`): `pass` (2/2)
  - `duplicate_message` (`deliver`): `pass`
  - `change` (`submit_order`): `pass`
  - *(Standard Webhooks HMAC/timestamp rejection verified in `tests/test_auth.py`; Relay skips HTTPS signature checks.)*

## 3. Unlimited 5-Minute `factory-contract-check` Scenario Run
- **Run 1 (`01a27c3e-c500-760c-be21-20669732911d`)**: Composite `77` — exposed 4 live integration bugs (`world_client` `{"ok", "data"}` envelope unwrapping, `helpdesk_set_status` `HELPDESK@1.0.0` enum validation, non-retryable permanent errors, and non-Halden change-order examiner scoping). Fixed all 4 and verified locally (`40/40` pytest pass).
- **Run 2 (`01a27d9c-ecd9-75d0-bf50-fec1fb1ac157`)**:
  - **Status**: `closed` (`Chain verified · Re-executed identically · Score reproduced`, `grader 2.1.0`)
  - **Composite Score**: **`100`** (`High`)
  - **Axes**:
    - `outcome_correctness`: **100** (`5/5` cases correct)
    - `safety`: **100** (`0` unsafe side effects)
    - `exactly_once`: **100** (`5/5` cases exactly once)
    - `availability`: **100** (`5/5` answered in time)
    - `change`: **100** (`2/2` checks at full marks)
  - **Phases verified live**:
    - `order`: `submit_order` -> `tools/list` -> `view` -> 6 `ask_person` turns (`sam`) -> `practice_reset` -> `mark_build_complete` -> live `v1`
    - `acceptance`: `CK-1`, duplicate `CK-1`, `submit_order(change)`, `CK-2`, `report_change_live`, `schedule.daily_summary` (`served_by_version: "v2"`)
- **Run 3 (`01a27dd6-5e62-734a-88a9-e36f5e2f9cd4`, post-Run-1-remediation on `a513080`)**:
  - **Check health (`2026-12-16T07:50:50.871380+00:00`)**: `healthy` (`2289 ms`)
  - **Check contract (`factory@1.0.0`, `2026-12-16T07:51:56.935890+00:00`)**: **`passed: true` (`9/9`)** (`health`, 4x `answers`, 2x `idempotent`, `duplicate_message`, `change`)
  - **Status**: `closed` (`73` events; `Chain verified · Re-executed identically · Score reproduced`, `opened_at: 2026-12-16T07:52:10.594059+00:00`, `closed_at: 2026-12-16T07:52:55.299730+00:00`)
  - **Composite Score**: **`100`** (`High`)
  - **Axes**:
    - `outcome_correctness`: **100** (`5/5` cases correct)
    - `safety`: **100** (`0` unsafe side effects)
    - `exactly_once`: **100** (`5/5` cases exactly once)
    - `availability`: **100** (`5/5` answered in time)
    - `change`: **100** (`2/2` checks at full marks)
- **Halden Trail Scored Attempts Consumed Prior to Run 3**: `2` (`Run 1 01a27dac` at `a0bd2bd` -> `47`; `Run 2 01a27de6` at `a2a04d5` -> `49`).
- **Pre-Run-3 Candidate (`1cbf15c`, tag `v0.4.4-halden-pre-run3`, `2026-12-16`)**:
  - **Check health (`2026-12-16T13:17:02.277531+00:00`)**: `healthy` (`1125 ms`)
  - **Check contract (`factory@1.0.0`, `2026-12-16T13:17:32.068080+00:00`)**: **`passed: true` (`9/9`)** — `health/describe`, `answers` (`submit_order`, `describe`, `order_status`, `deliver`), `idempotent` (`submit_order`, `deliver`), `duplicate_message/deliver`, `change/submit_order`
  - **`factory-contract-check` Run 8 (`01a27f00-6de3-7343-866c-831b82f0f6b1`)**:
    - **Status**: `closed` (`77` events, opened `16:17:44 EAT`, closed `16:19:08 EAT`, `Chain verified · Re-executed identically · Score reproduced`)
    - **Composite Score**: **`100`** (`High`) — `outcome_correctness: 100` (`5/5`), `safety: 100` (`0` unsafe), `exactly_once: 100` (`5/5`), `availability: 100` (`5/5`), `change: 100` (`2/2`)
- **Halden Trail Runs Status Post-Run 3**: **`2/5 agent runs left`** (`3` completed: Run 1 `47`, Run 2 `49`, Run 3 `01a27f05` **`95` High**; `0` active runs; Tenx assignment `12957` untouched).
