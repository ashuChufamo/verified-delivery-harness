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
- **Halden Trail Scored Attempts Consumed**: **`0`** (`5/5` agent runs remain untouched; Tenx assignment `12957` still `0 of 3`).
