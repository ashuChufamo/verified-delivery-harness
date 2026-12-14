# Results

## Phase 1A & Phase 2 Verification (`2026-12-14`)

| Check | Outcome | Details | Source |
|---|---|---|---|
| `.venv/bin/pytest -v` | Passed (`23/23` in `4.02s`, `0` failed, `0` skipped) | Auth/HMAC, SQLite idempotency, budget kill switch, examiner isolation, Z3 invariants, Discovery & Mold, R1-R12 + E1-E10 + 17 boundary/adversarial tests, 7/7 mutations, 40-ticket local simulation | `tests/*.py` |
| `scripts/run_local_simulation.py` (**LOCAL SIMULATION — NOT Sim Hours**) | Passed (`40` synthetic tickets, `46` deliveries) | `20` pre-change (`v1`) + `20` post-change (`v2`), scheduled event, approvals, duplicates, 503 outages, prompt injection; `0` unauthorized money moves, `8` ledger entries, `2` release commits verified | `scripts/run_local_simulation.py` |
| Independent Examiner (`v2`, `repeats=2`) | Passed (`33/33` checks, `7/7` mutants caught) | Full `R1`–`R12` + `SYS-SECURITY` + `Z3` coverage; all 7 planted mutations caught | `src/harness/examiner.py` |
| Docker `linux/amd64` build & runtime | Passed (`amd64/linux`, `370,114,203` bytes, `1.736s` startup, `71.03MiB` RAM) | `PORT=9123` on `0.0.0.0`, `/healthz` OK, signed MCP `describe`/`submit_order`/`order_status`/`deliver` OK, SQLite persistence verified across container destroy + recreate | `Dockerfile` |
| Public `ngrok` reachability | Passed (`200 OK` on `/healthz`) | Public tunnel `https://1462-196-189-145-229.ngrok-free.app` forwarding to local `0.0.0.0:8000` | `scripts/contract_smoke.py` |
| Live Sim Hours 5-minute contract check | Pending registration | Awaiting Sim Hours registration (`My agents -> Harness, Factory contract v1`) and secret placement in `.env` | Sim Hours |
