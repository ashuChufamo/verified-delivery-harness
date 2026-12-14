# Grading Readiness Matrix (All Four Submissions)

This document maps every official rubric row across all four Week 2 submissions to verified executable evidence and clearly distinguishes **local/synthetic verification** from **live Sim Hours evidence**.

---

## 1. Interim: The Halden Trail Run (Due Wednesday 20:00 UTC)
- **End to end**:
  - Local & Docker front door (`src/harness/server.py`, `src/harness/auth.py`): Bearer + `X-SimHours-Signature` HMAC-SHA256 verified (`tests/test_auth.py`, `tests/test_front_door_mcp.py`, `tests/test_realworld_mcp_and_routing.py`).
  - Public `ngrok` tunnel verified at `https://1462-196-189-145-229.ngrok-free.app/mcp` (`/healthz` `200 OK`).
  - Blue-green change-over and restart recovery verified (`tests/test_halden_policy_e1_to_e10_and_boundaries.py`).
  - **Live Sim Hours Status**: Awaiting `SIMHOURS_REGISTRATION_SECRET` configuration to run the 5-minute contract check; `3/3` scored runs remain untouched.
- **Results on the solved case**:
  - All `R1`–`R12` rules, `E1`–`E10` examples, 17 boundary/adversarial cases, and post-change `E1` & `E3` (`$167.20`) verified (`tests/test_halden_policy_e1_to_e10_and_boundaries.py`).
  - 40-ticket / 46-delivery **LOCAL SIMULATION** (`scripts/run_local_simulation.py`) reconciled via `scripts/audit_evidence.py`.
- **Understanding (Parrot Interview)**:
  - Maintained continuously in `INTERVIEW_SOURCE_OF_TRUTH.md` (exact function names, execution order, R6-vs-bonus reconciliation, change-over pinning, and gaps).

---

## 2. Final 1: Friday Unseen Client Run (Due Saturday 20:00 UTC)
- **Discovery & Outcomes**:
  - Domain-independent `DiscoveryEngine` (`src/harness/discovery.py`) calls `world_brief`, `tools/list`, and `world_ask` (`<= 60` questions), detects conflicts/missing requirements, compiles validated 14-section `Mold` (`src/harness/mold.py`), and drives `MoldDrivenApp` (`src/harness/policy_runtime.py`).
  - Demonstrated across two synthetic unseen domains (`tests/test_unseen_domains.py`: Appointment Scheduling & Inventory Replenishment) with zero scenario-specific branches in shared orchestration.
  - **Gap for Friday**: For arbitrary non-Halden domains where `world_brief` provides unstructured rules only in prose rather than structured rules, LLM-assisted rule synthesis via `ModelGatewayClient` during `analyse_mold` / `implement` will need live gateway testing once `SIMHOURS_MODEL_*` is available.
- **Live Operation**:
  - Transport (`order_id`, `request_id`) + business (`business_idempotency`) idempotency (`src/harness/db.py`), 503/timeout retries (`src/harness/world_client.py`), ticket policy pinning, and zero-downtime blue-green cutover (`src/harness/runtime_manager.py`).

---

## 3. Final 2: Sandbox Run (`linux/amd64` OCI Container, Due Saturday 20:00 UTC)
- **Runs on its own & Built inside the sandbox**:
  - `Dockerfile` targets `linux/amd64`, serves `$PORT` on `0.0.0.0`, uses pinned `requirements.txt`, embeds zero personal credentials, and runs generated apps in-process (no Docker-in-Docker).
  - Verified inside strict `--network none` container (`scripts/verify_docker_sandbox.py`: `370,252,960` bytes, `505.4s` build, `1.684s` startup, `3.072s` execution, `81.51MiB` RAM, `412K` disk) using `PORT`, `SIMHOURS_WORKDIR`, `SIMHOURS_EXAMINER_DIR`, `SIMHOURS_GIT_REMOTE`, `SIMHOURS_MODEL_*`, and `SIMHOURS_BUDGET_USD`, pushing both `v1` and `v2` release commits to `SIMHOURS_GIT_REMOTE`.
  - **Gap**: Needs push to Sim Hours container registry and live sandbox run once Friday opens / registry credentials are used.

---

## 4. Final 3: Code & Records (Due Saturday 20:00 UTC)
- **Discovery and molds**: `conversations/` JSONL provenance + `mold.json` / `MOLD.md` with `confirmed` vs `default` status, reason, and `check_id` (`src/harness/discovery.py`, `src/harness/mold.py`).
- **Build and traceability**: Harness-owned repos/issues/commits (`src/harness/git_ops.py`) with Friday `2026-12-18T06:00:00Z` timestamp gate, `RELEASES.md`, `ledger/`, and single automated audit command `scripts/audit_evidence.py`.
- **Checks and gate**: `ExaminerVault` (`src/harness/examiner_isolation.py`) + `IndependentExaminer` (`src/harness/examiner.py`) running generated `app.py` in isolated subprocesses against `practice_reset`, `33/33` checks (`2×` money repeats), `Z3` formal proofs (`src/harness/z3_checks.py`), `7/7` executable mutants caught, and verified release gate blocking broken builds (`tests/test_discovery_and_examiner.py`).
- **Deployment and traffic**: `BlueGreenRuntimeManager` + `deliveries/` JSONL attribution + SQLite persistence across restarts.
- **Routing and cost**: `StageRouter` + `ModelGatewayClient` (`src/harness/router.py`, `src/harness/gateway.py`) with Week 1 attribution (`routed-harness-week1` preserved untouched), allowlist, stage budgets, reserved change-order budget, and 429 cooldown.
- **Claims & Sync**: `CLAIMS.md` honest gap disclosures; `scripts/verify_repo_sync.py` enforces `local HEAD == origin/main`.
