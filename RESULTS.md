# Results

## Phase 1A, 2, 2B & 3 Verification (`2026-12-14`)

| Check | Outcome | Details | Source |
|---|---|---|---|
| `.venv/bin/pytest -v` | Passed (`30/30`, `0` failed, `0` skipped) | Auth/HMAC, SQLite transport/business idempotency, budget kill switch, Z3 proofs (`refund_cap_cents`, `principal_plus_promo_cap_cents`, `approval_threshold_cents`, `kit_proration_bound`), executable isolated Examiner + `7/7` mutants + release-gate blocking + repair loop, E1–E10 + 17 adversarial/boundary tests, 40-ticket local simulation, evidence audit, and 2 synthetic unseen-domain rehearsals | `tests/*.py` |
| `scripts/run_local_simulation.py` (**LOCAL SIMULATION — NOT Sim Hours**) | Passed (`40` synthetic tickets, `46` deliveries) | `20` pre-change (`v1`) + `20` post-change (`v2`), scheduled event, approvals, duplicates, 503 outages, prompt injection; `0` unauthorized money moves, `10` ledger entries, `2` release commits verified; reconciled via `scripts/audit_evidence.py` | `scripts/run_local_simulation.py`, `scripts/audit_evidence.py` |
| Synthetic Unseen-Domain Rehearsals (**SYNTHETIC REHEARSAL — NOT Sim Hours**) | Passed (`2/2` domains) | Appointment Scheduling (`northline-clinic`) and Inventory Replenishment (`summit-warehouse`) executed through generalized `OrderPipeline` + `MoldDrivenApp` + `IndependentExaminer` with 503s, approvals, duplicates, scheduled jobs, and `v1`→`v2` change-over | `tests/test_unseen_domains.py` |
| Restricted Docker `linux/amd64` Sandbox (`scripts/verify_docker_sandbox.py`) | Passed (`--network none`) | `amd64/linux`, `370,252,960` bytes, `505.4s` build, `1.684s` startup, `3.072s` execution, `81.51MiB` RAM, `412K` disk; all `SIMHOURS_*` env vars tested; both `v1` and `v2` commits verified in `SIMHOURS_GIT_REMOTE` | `Dockerfile`, `scripts/verify_docker_sandbox.py` |
| Public `ngrok` reachability | Passed (`200 OK` on `/healthz`) | Public tunnel `https://1462-196-189-145-229.ngrok-free.app` forwarding to local `0.0.0.0:8000` | `scripts/contract_smoke.py` |
| Live Sim Hours 5-minute contract check | Pending registration | Awaiting `SIMHOURS_REGISTRATION_SECRET` in `.env` | Sim Hours |
