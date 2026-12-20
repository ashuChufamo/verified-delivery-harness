# Grading Readiness Matrix (Strict Phase 3B Audit)

> Historical snapshot — superseded by [FINAL_RUBRIC_AUDIT.md](FINAL_RUBRIC_AUDIT.md) for the second-round submission.

---

## A. Wednesday Halden Trail Interim (Sim Hours)
- **End to end**:
  - Implementation: `FastAPI` + `MCPServer` front door (`server.py`, `auth.py`), `WorldClient` (`world_client.py`), `BlueGreenRuntimeManager` (`runtime_manager.py`).
  - Evidence: `tests/test_front_door_mcp.py`, `tests/test_realworld_mcp_and_routing.py`, public `ngrok` `/healthz` `200 OK`.
  - Remaining weakness: Live 5-min contract check not yet executed in Sim Hours.
  - Required action: Set `SIMHOURS_REGISTRATION_SECRET` in `.env`, restart server, pass contract check, then run Halden Trail Run 1.
  - **Defensible 5/5 currently?**: **Not yet (pending live contract check & Run 1)**; technically ready once secret is set.
- **Results on the solved case**:
  - Implementation: `R1`–`R12` + `v2` holiday policy (`halden_trail.py`), Mold-driven `PolicyConfig.from_mold()`, integer cents, `virtual_now`, untrusted NLU separation.
  - Evidence: `tests/test_halden_policy_e1_to_e10_and_boundaries.py` (`E1`–`E10` + 17 boundary/adversarial cases), `scripts/run_local_simulation.py` (40 synthetic tickets / 46 deliveries).
  - Remaining weakness: Mock world schemas may differ slightly from live Halden world tool schemas (mitigated via `tools/list` & tolerant response parsing).
  - **Defensible 5/5 currently?**: **Locally yes; live Sim Hours pending Run 1.**
- **Understanding**:
  - Evidence: `INTERVIEW_SOURCE_OF_TRUTH.md` synchronized with exact functions, R6-vs-bonus reconciliation, and change-over flow.
  - **Defensible 5/5 currently?**: **Yes.**

---

## B. Friday Unseen-Client Live Run (Sim Hours)
- **Discovery, Outcomes & Safety**:
  - Implementation: `DiscoveryEngine` + `compile_rules_from_prose()` + optional `ModelGatewayClient` synthesis + `AutonomousBuilder` standalone codegen + `MoldDrivenApp`.
  - Evidence: Rehearsals A & B (`tests/test_unseen_domains.py`) + Blind 4th-domain `Apex Field Equipment` (`tests/test_blind_generalization.py`) including prose-only, stakeholder mutation, and mock LLM gateway.
  - Remaining weakness: Live `SIMHOURS_MODEL_*` LLM gateway has not yet been tested; complex unseen prose rules without a live LLM depend on `compile_rules_from_prose()` regex/pattern coverage.
  - **Defensible 5/5 currently?**: **Partial (strong deterministic/prose & mock-gateway foundation; needs live metered gateway test on an unseen prose domain).**
- **Live Operation**:
  - Implementation: SQLite `BEGIN IMMEDIATE` transport + business idempotency, `BlueGreenRuntimeManager`, `ticket_policies` pinning, `live_notify_retry_pending`.
  - Evidence: `tests/test_changeover_stress.py`, `tests/test_db_idempotency.py`.
  - **Defensible 5/5 currently?**: **Yes (architecture & stress verified locally; live shift pending Friday).**

---

## C. Saturday Sandbox Evaluation (`linux/amd64` Container)
- **Runs on its own & Built inside sandbox**:
  - Implementation: `Dockerfile` (`python:3.12-slim`, `git config safe.directory '*'`, `uvicorn --port $PORT`).
  - Evidence: `scripts/verify_restricted_network_sandbox.py` (`--internal` Docker network, external internet blocked, `SIMHOURS_MODEL_OPENAI_BASE_URL` called, `v1` & `v2` commits in `SIMHOURS_GIT_REMOTE`, `67.96MiB` RAM, `468K` disk).
  - Remaining weakness: Not yet pushed to Sim Hours registry or executed in Sim Hours' actual sandbox.
  - **Defensible 5/5 currently?**: **Container build & restricted-network integration verified; registry push & live sandbox run pending.**
- **Cost & Live Operation**:
  - Evidence: `scripts/benchmark_routing.py` shows deterministic app at `$0.00/delivery` (`$0.004395` build/change total on mock gateway vs `$0.0810` single-model baseline).
  - **Defensible 5/5 currently?**: **Pending live metered Sim Hours run.**

---

## D. Saturday Code & Evidence Evaluation
- **Discovery and molds**: `conversations/` JSONL + 14-section `mold.json`/`MOLD.md` with `confirmed`/`default` + reasons (`tests/test_discovery_and_examiner.py`). **5/5 ready (once live runs populate `conversations/`)**.
- **Build and traceability**: `git_ops.py` + `ISSUES.jsonl` + `RELEASES.md` + `ledger/` + `scripts/audit_evidence.py` + Friday `2026-12-18T06:00:00Z` gate. **Weakness**: `HARNESS_GITHUB_TOKEN` not yet set for live GitHub repo/issue creation. **4/5 until bot token configured, 5/5 once configured.**
- **Checks and gate**: `ExaminerVault` (`0700`/`0600`), stripped-env standalone subprocess execution, `practice_reset`, `7/7` executable mutants (`returns_and_refunds`), AST-linked Z3 proofs (`z3_checks.py`), gate blocking broken builds. **Weakness**: Unseen domains run Mold-derived boundary checks rather than custom 7-mutant suites. **5/5 for Halden, strong 4–5/5 general.**
- **Deployment and traffic**: `BlueGreenRuntimeManager`, `deliveries/` attribution, `tests/test_changeover_stress.py`. **5/5 ready.**
- **Routing and cost**: `StageRouter` + `ModelGatewayClient` + `RESULTS.md` + `scripts/benchmark_routing.py` (mock gateway; needs live gateway measurements on Friday). **4/5 until live gateway ledger captured.**
- **Claims**: `CLAIMS.md` cites verified files and explicitly discloses all gaps & limitations. **5/5 ready.**
