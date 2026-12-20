# Verified Delivery Harness (Week 2)

An automated delivery harness implementing Sim Hours **Factory contract v1** over MCP + HTTPS.

## Quick Start (Local)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # Set SIMHOURS_REGISTRATION_SECRET
PYTHONPATH=src uvicorn harness.server:app --host 0.0.0.0 --port 8000
```

Run tests:

```bash
.venv/bin/pytest
```

Build `linux/amd64` container:

```bash
docker build --platform linux/amd64 -t verified-delivery-harness:latest .
```

## Registered Harnesses & Models

- **Harnesses** (`describe.harnesses`):
  - `python-verified-harness`
  - `deterministic-runtime`
  - `z3-invariant-prover`
- **Models** (`describe.models`):
  - `deterministic/python-rule-engine` (tier 0)
  - `openai-compatible/gemini-3.1-flash-lite` (tier 1)
  - `openai-compatible/gemini-3.8-flash` (tier 2)
  - `openai-compatible/gemini-3.5-flash` (tier 3)

## GitHub Bot Identity & Sandbox Git Remote

Two separate git modes are supported in [`src/harness/git_ops.py`](src/harness/git_ops.py):

1. **Harness Dedicated GitHub Bot Identity** (live runs outside sandbox):
   - Set `HARNESS_GITHUB_TOKEN`, `HARNESS_GITHUB_OWNER`, `HARNESS_GIT_AUTHOR_NAME`, and `HARNESS_GIT_AUTHOR_EMAIL` in `.env`.
   - Required fine-grained PAT / GitHub App repository permissions:
     - **Repository creation**: `Administration: Read and write` (or user/org `repo` scope on classic PAT)
     - **Issue creation**: `Issues: Read and write`
     - **Code commits & release pushes**: `Contents: Read and write`
     - **Remote verification**: `Metadata: Read`
2. **Sim Hours Sandbox Mode** (`SIMHOURS_GIT_REMOTE` set):
   - Uses `SIMHOURS_GIT_REMOTE` directly for `origin` pushes (`git -c safe.directory=*`) without requiring GitHub API tokens.

## Evidence & Reports

- [RESULTS.md](RESULTS.md) — all scored runs (Halden 47/49/95; Larkspur 0/30/4/68/79/85/**91**) with per-axis evidence links.
- [CLAIMS.md](CLAIMS.md) — verified claims, miss post-mortems, client trust matrix, limitations.
- [TRACEABILITY.md](TRACEABILITY.md) — run→order→issue→commit→verdict→release→delivery chains; `scripts/validate_traceability.py` re-verifies them.
- [CHECKS_AND_GATE.md](CHECKS_AND_GATE.md) — examiner coverage matrix, check anatomy, blocked vs passed releases, mutation/Z3 scope.
- [ROUTING_EVIDENCE.md](ROUTING_EVIDENCE.md) — ledger-measured routing decisions with cost/latency.
- [INTERVIEW_SOURCE_OF_TRUTH.md](INTERVIEW_SOURCE_OF_TRUTH.md) — interview answers pinned to real paths/IDs.
- [FINAL_RUBRIC_AUDIT.md](FINAL_RUBRIC_AUDIT.md) — remediation status per grading criticism.
- `ledger/`, `conversations/`, `deliveries/`, `examiner_vault/`, `evidence/` — raw artifacts.

## Attribution & Reused Concepts

- **Stage & Model Routing Principles**: Adapted from Week 1's [`routed-harness-week1`](../routed-harness-week1/DESIGN.md) (`policy/router-policy.json` v0.4.0, `src/router.ts`, `src/cost.ts`), preserved unchanged in its own directory. Reused concepts: deterministic policy-clamped tier floors (`default`, `sensitive`, `failure` step-up), budget ceiling clamping, and cost-aware separation of deterministic work from LLM calls. Implemented natively in Python (`src/harness/router.py`) without runtime dependency on Pi.
- **Libraries**: FastAPI, Uvicorn, Official MCP Python SDK (`mcp`), Pydantic, SQLite (`sqlite3`), Z3 (`z3-solver`), HTTPX, Pytest.
