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

## Attribution & Reused Concepts

- **Stage & Model Routing Principles**: Adapted from Week 1's [`routed-harness-week1`](../routed-harness-week1/DESIGN.md) (`policy/router-policy.json` v0.4.0, `src/router.ts`, `src/cost.ts`), preserved unchanged in its own directory. Reused concepts: deterministic policy-clamped tier floors (`default`, `sensitive`, `failure` step-up), budget ceiling clamping, and cost-aware separation of deterministic work from LLM calls. Implemented natively in Python (`src/harness/router.py`) without runtime dependency on Pi.
- **Libraries**: FastAPI, Uvicorn, Official MCP Python SDK (`mcp`), Pydantic, SQLite (`sqlite3`), Z3 (`z3-solver`), HTTPX, Pytest.
