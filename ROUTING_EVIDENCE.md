# Routing Evidence

Measured routing decisions from the real ledger — not mock benchmarks. All figures reconcile against `ledger/larkspur-pantry.jsonl` (100 rows) and `ledger/halden-trail.jsonl` (30 rows); `scripts/audit_evidence.py` verifies file↔SQLite parity.

## Routing policy (`src/harness/router.py`)

`StageRouter.route_stage` is deterministic: stage floors (`analyse_mold`/`examine`/`repair` → tier ≥2; sensitive orders → tier ≥2; prior failures → step-up to ≥2), `deploy`/`gate_z3`/`idempotency_check` → tier 0 deterministic-runtime. Within a tier it picks the **cheapest allowed model** (`min by (tier, input_usd_per_million)`), and `examine` must differ from the builder model (`prefer_distinct_from`). A low-budget clamp forces non-sensitive stages to ≤tier 2; 25% of the order budget is reserved for mid-shift change orders.

## Measured decisions — Larkspur run 8 (`01a29080`, harness `49cf38b`)

| Stage | Selected | Alternative | Reason | Tokens (in/out) | Cost | Latency | Outcome |
|---|---|---|---|---|---|---|---|
| `discover` (v1) | `gemini-3.1-flash-lite-preview` | higher tiers allowed but costlier | min-tier 1, cheapest | 2586/662 | $0.00039 | 3.6 s | ok |
| `analyze` (v1) | `gemini-3.1-flash-lite-preview` | same | min-tier 1 | 2541/1018 | $0.00050 | 4.8 s | ok |
| `implement` (v1) | deterministic build (`gemini-3.8-flash` label) | — | template emit, no LLM call | 0 | $0.00 | 77 ms | ok → commit `4cc4be4f` |
| `examine` (v1) | `gemini-3-flash-preview` | builder's model excluded | tier floor ≥2 **+ distinct-from-builder** | 3261/242 | $0.00236 | 23.9 s | ok |
| `examine_and_gate` (v1) | `gemini-3.5-flash` (gate harness) | — | deterministic gate; E2E subprocess | 0 | $0.00 | 27.0 s | **passed** `14/14` |
| `deploy` (v1) | `deterministic/python-rule-engine` | — | tier 0, no LLM variance | 0 | $0.00 | 2.5 s | live `4cc4be4f` |
| `discover`/`analyze` (v2) | `gemini-3.1-flash-lite-preview` | same | same policy | 2599/323, 3383/1147 | $0.00029/$0.00060 | 3.5/4.2 s | ok |
| `implement` (v2) | deterministic build | — | template emit | 0 | $0.00 | 70 ms | ok → commit `ad1dc802` |
| `examine` (v2) | `gemini-3-flash-preview` | builder's model excluded | distinct examiner | 3361/2229 | $0.00837 | 16.4 s | ok |
| `examine_and_gate`/`deploy` (v2) | deterministic | — | tier 0 | 0 | $0.00 | 18.2 s/1.2 s | passed `23/23`, live |

**Run-8 model spend**: ~$0.0125 across 8 metered gateway calls (sum over `cost_usd` where tokens > 0). Deterministic stages (`implement`, `examine_and_gate`, `deploy`) recorded $0 — the stage's *label* names the routed model class, but no gateway call was made; that distinction is deliberate: cost accrues only where a model actually ran.

## A concrete routing choice

`examine` v2 selected `gemini-3-flash-preview` over the cheaper `gemini-3.1-flash-lite-preview` because (a) the stage floor is tier ≥2 and (b) `prefer_distinct_from` excluded the builder's model class — an independence requirement, not a cost minimum. The lite model used for `discover`/`analyze` (tier 1, $0.0003–0.0006/call) would have saved ~$0.008 but is below the floor — measured, not estimated.

## Measured vs counterfactual

- **Measured**: all rows above come from recorded ledger entries with real token counts and latency.
- **Counterfactual/local**: `scripts/benchmark_routing.py` results in RESULTS.md are a **local mock-gateway** benchmark ($0.001800/delivery single-model vs $0.00/delivery deterministic, −94.6%); useful as design evidence but explicitly not a live measurement.
- **Sim Hours cost axis**: the platform's own `cost` axis was `not measured` (the run used no Sim Hours-side model gateway); our spend is the harness's own gateway usage recorded in `ledger/`, a separate figure.

## Gateway reliability (honest)

During run 7 (`01a2902f`) 23 gateway calls failed under a Sim Hours-side degradation window; the pipeline's deterministic paths (implement/gate/deploy) were unaffected, and `world_client` retries absorbed world-tool 5xx. No provider fallback fired in run 8's ledger — the only observed "fallback" is the stage-level repair loop (`implement` attempt 0 → gate fail → `repair` attempt 1 → re-gate), visible in `ledger/larkspur-pantry.jsonl` for runs `01a28e65`/`01a28f5e`/`01a2902f`.
