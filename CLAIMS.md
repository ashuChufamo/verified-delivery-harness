# Claims & Known Gaps

## Verified Claims (Phase 1A & Phase 2)
- **GitHub Sync & Reproducibility**: Private repository `ashuChufamo/verified-delivery-harness` pushed to `main` and verified via fresh clone + `pip install -r requirements.txt` + `pytest` (`scripts/verify_repo_sync.py`, [README.md](README.md)).
- **Docker `linux/amd64` Readiness**: Container builds cleanly for `amd64/linux` (`370,114,203` bytes), honors `PORT`, executes signed MCP calls, runs generated products in-process without Docker-in-Docker, and persists SQLite state across container restarts ([Dockerfile](Dockerfile), [RESULTS.md](RESULTS.md)).
- **Factory Contract v1 & Public Tunnel**: Front door (`describe`, `submit_order`, `order_status`, `deliver`) verified locally and inside Docker; live `ngrok` HTTPS endpoint reachable at `https://1462-196-189-145-229.ngrok-free.app/mcp` ([src/harness/server.py](src/harness/server.py)).
- **Halden Trail Policy, Discovery & Examiner**: All `R1`–`R12` rules, `E1`–`E10` examples, 17 boundary/adversarial cases, `v1`→`v2` holiday change-over, `R6`-vs-bonus conflict discovery, `33/33` isolated examiner checks (`repeats=2`), `7/7` caught mutations, and a 40-ticket **local synthetic simulation** passed ([src/harness/products/halden_trail.py](src/harness/products/halden_trail.py), [src/harness/examiner.py](src/harness/examiner.py), [scripts/run_local_simulation.py](scripts/run_local_simulation.py)).

## Known Gaps (Disclosed Honestly)
- **Live Sim Hours Contract Check & Halden Trail Run**: Not yet executed in Sim Hours because Sim Hours registration (`My agents -> Harness, Factory contract v1`) requires the user's Sim Hours account action and registration secret.
- **Unseen Client Generalization (Phase 3)**: `DiscoveryEngine` and `ExaminerVault` are general-purpose, while the generated app runtime currently synthesizes Halden Trail (`R1`–`R12`) deterministically and falls back to an idempotent stub for arbitrary domains; LLM-driven code synthesis for Friday's unseen client is scheduled for Phase 3.
- **GitHub Bot Identity Live Push**: Product repository creation and commits are tested end-to-end against local bare remotes (`workdir/remotes/`); live GitHub App / bot PAT repo creation awaits dedicated bot credentials in `.env`.
- **NLU Keyword Extractor**: `extract_customer_signals` uses deterministic pattern matching rather than a model classifier; subtle customer phrasing outside known patterns in unseen domains will require Phase 3 structured NLU extraction (still strictly separated from deterministic policy/money execution).
