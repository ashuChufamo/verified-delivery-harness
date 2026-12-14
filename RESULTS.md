# Results

## Phase 1A, 2, 2B, 3 & 3B Verification (`2026-12-14`)

| Check | Outcome | Details | Source |
|---|---|---|---|
| Full `pytest` Suite (`.venv/bin/pytest -v`) | Passed (`37/37` in `34.55s`, `0` failed, `0` skipped) | Covers auth, DB idempotency, budget/kill-switch, OS/env examiner isolation, Z3 AST/half-up proofs, E1–E10 + 17 boundary/adversarial tests, 7/7 executable mutants + gate blocking/repair, 40-ticket local simulation, evidence audit, Rehearsals A & B, Blind 4th-domain generalization + stakeholder mutation + LLM gateway, and Change-Over Stress suite | `tests/*.py` |
| Blind 4th-Domain Generalization (`Apex Field Equipment`, frozen harness `533e500`) | Original frozen attempt: `ASSET-1/2/3`, `LLM gateway` passed; `ASSET-4` missed due to `__ne` on absent `priority_override` (`533e500` preserved). Post-fix: all checks + stakeholder mutation + metered LLM gateway (`$0.0012`, `630` tokens) passed | Unstructured prose + `tools/list` only; zero domain-specific branches in harness | `tests/test_blind_generalization.py` |
| Controlled Routing Benchmark (`scripts/benchmark_routing.py`, **LOCAL METERED MOCK GATEWAY**) | Passed (`40` identical tickets) | Single-model Tier 3: `$0.081000` (`$0.001800/deliv`, `2722.75ms`); Stage-routed: `$0.034995` (`$0.000765/deliv`, `2109.77ms`); Deterministic app: `$0.004395` (`$0.00/deliv`, `40/40` ok, `299.71ms`); Model-assisted narrow NLU: `$0.005595` (`$0.000030/deliv`, `786.60ms`) | `scripts/benchmark_routing.py` |
| Restricted-Network Docker Sandbox (`scripts/verify_restricted_network_sandbox.py`, **LOCAL `--internal` DOCKER NETWORK**) | Passed (`amd64/linux`) | Image `370,361,373` bytes; `2.649s` cached build; `1.671s` startup; `2.52s` exec; `0.37%` CPU / `67.96MiB` RAM; `468K` disk; external internet blocked; `2` gateway calls (`$0.0022`), `19` world calls, `v1` & `v2` commits verified in `SIMHOURS_GIT_REMOTE` | `scripts/verify_restricted_network_sandbox.py` |
| 40-Ticket Halden Simulation (**LOCAL SIMULATION — NOT Sim Hours**) | Passed (`40` tickets, `46` deliveries) | `0` unauthorized money moves, `10` ledger entries, `2` release commits; reconciled via `scripts/audit_evidence.py` | `scripts/run_local_simulation.py` |
| Public `ngrok` Reachability | Passed (`200 OK` on `/healthz`) | `https://1462-196-189-145-229.ngrok-free.app` | `scripts/contract_smoke.py` |
| Live Sim Hours 5-Min Contract Check | Pending registration | Awaiting `SIMHOURS_REGISTRATION_SECRET` in `.env` | Sim Hours |
