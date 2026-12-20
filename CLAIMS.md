# Claims & Known Gaps

## Verified Claims (Backed by Executable Tests & Recorded Artifacts)
- **Standalone Product Code Generation**: `AutonomousBuilder` emits self-contained `app.py` and `runtime_lib.py` (plus `halden_engine.py` for Halden) with zero `harness.*` imports, verified executing in an isolated subprocess with `PYTHONPATH=repo_dir` only ([src/harness/builder.py](src/harness/builder.py), [tests/test_examiner_isolation.py](tests/test_examiner_isolation.py)).
- **Prose & Gateway-Driven Generalization**: Frozen harness (`533e500`) generalized to a blind 4th domain (`Apex Field Equipment`, unstructured prose + `tools/list` only) across 3 existing domains + 1 blind domain, and stakeholder answer mutation flipped generated app behavior without source edits ([src/harness/prose_compiler.py](src/harness/prose_compiler.py), [tests/test_blind_generalization.py](tests/test_blind_generalization.py)).
- **Examiner Isolation & 7/7 Mutant Gate**: `ExaminerVault` (`0700`/`0600` permissions), stripped-env subprocess execution, `practice_reset` per money repeat, `7/7` caught executable mutants, and release-gate blocking verified ([src/harness/examiner.py](src/harness/examiner.py), [tests/test_discovery_and_examiner.py](tests/test_discovery_and_examiner.py)).
- **Non-Tautological Z3 Proofs**: AST-linked approval operator extraction and `ROUND_HALF_UP` sequential kit-cap + promotional bonus proofs produce real counterexamples on defective code ([src/harness/z3_checks.py](src/harness/z3_checks.py), [tests/test_z3_invariants.py](tests/test_z3_invariants.py)).
- **Change-Over Stress & Routing Savings**: Zero dropped deliveries, zero duplicate payouts across slow in-flight cutover, restart recovery, and failed `report_change_live` ([tests/test_changeover_stress.py](tests/test_changeover_stress.py)); deterministic/routed strategies cut mock-gateway delivery cost from `$0.001800` to `$0.00` (`-94.6%` total cost) ([scripts/benchmark_routing.py](scripts/benchmark_routing.py)).
- **Restricted-Network Sandbox Readiness**: Verified inside `--internal` Docker network (`amd64/linux`, external internet blocked, `SIMHOURS_*` env vars, `v1` & `v2` pushed to `SIMHOURS_GIT_REMOTE`) ([scripts/verify_restricted_network_sandbox.py](scripts/verify_restricted_network_sandbox.py)).

## Live Sim Hours Verified Claims & Known Gaps (Updated after Halden Run 1, `2026-12-16`)
- **Live Factory Contract v1 & Relay Integration**: `ashu-verified-delivery-relay` passed the 9-rule Check contract (`9/9`) and live `factory-contract-check` Run 2 (`01a27d9c-ecd9-75d0-bf50-fec1fb1ac157`, Composite `100` High across `outcome_correctness`, `safety`, `exactly_once`, `availability`, `change`) at baseline commit `a0bd2bd` ([CONTRACT_CHECK_EVIDENCE.md](CONTRACT_CHECK_EVIDENCE.md)).
- **Live Halden Trail Run 3 Outcome (`95`, `High`; `01a27f05-05e7-7466-920c-bbaf694cf962` on `1cbf15c`)**: Executed live `halden-trail` through all phases (`612` ATIF events, `0` unsafe side effects), scoring **`95` High** (`+49` above No-app baseline `46`, Reference `100`): `safety: 100`, `exactly_once: 100` (`48/48`), `consistency: 100` (`7/7`), `availability: 98` (`47/48`), `discovery: 94` (`16/17`, `0` late), `change: 91` (`1/2`), `outcome_correctness: 90` (`37/41`). Executed `20` live refunds, `2` store credits, `4` replacement calls (`2` ok, `2` live `out_of_stock` fallback refunds), `5` approvals (`4` approved, `1` rejected), `24` labels, `20` settled refund webhooks, and zero duplicate payouts across duplicate webhooks (`evt_3`) and `7/7` consistency re-deliveries ([HALDEN_RUN_3_REPORT.md](HALDEN_RUN_3_REPORT.md)).
- **Remaining Run 3 Misses (4 Tickets + 1 Discovery Item)**:
  1. `TK-107` (`v1`) & `TK-126` (`v2`) issued `payments_credit` to `order.customer` (`cust-107b` / `cust-126b`, gift buyer) instead of `ticket.customer` (`cust-107` / `cust-126`, gift recipient) in `src/harness/products/halden_trail.py:1130-1132, 1205`.
  2. `TK-125` (`v2`, `ap_4` rejected) posted a private note and set `status="with_person"` with `0` money moved (`safety: 100`), but omitted a customer `helpdesk_reply` (`src/harness/products/halden_trail.py:1350-1364`).
  3. `TK-122` (`v2`, fault `#416`) exhausted `4` `WorldClient` `helpdesk_get_ticket` attempts (`8412.4 ms`, `elapsed_ms: 11969 ms` on `endpoint.answered`) while the injected `503` outage remained active (`src/harness/world_client.py`).
  4. `requirement 17` (`f-306`, numerically between Tomas `f-305` and Ivy `f-307`) was not disclosed (`16/17` discovery) in [HALDEN_RUN_3_FAILURE_ANALYSIS.md](HALDEN_RUN_3_FAILURE_ANALYSIS.md).
- **Live GitHub Bot API Push**: `HARNESS_GITHUB_TOKEN` and `HARNESS_GITHUB_OWNER` are not yet set in `.env`; Run 3 `RELEASES.md` recorded the harness repo URL (`6a61863a` & `7385ccbc` exist in `workdir/products/halden-trail/.git`). Standalone public bot-owned product repos remain required before final Friday grading.
- **Live Metered LLM Gateway**: Model-driven synthesis and routing benchmarks ran against local OpenAI-compatible mock gateways (`cost: not measured` in Run 1, no model gateway configured).
- **Unstructured Prose Limits Offline**: Deterministic `compile_rules_from_prose()` handles common conditional thresholds, expiry windows, deductibles, escalations, and schedules, but complex multi-clause unseen domains without structured schemas rely on live LLM synthesis (`gateway_synthesize_fn`). On frozen attempt `533e500`, `ASSET-4` failed initially due to `__ne` returning `False` on absent optional keys (subsequently fixed).
- **OS Same-UID Trust Boundary**: In single-UID containers without separate OS user accounts, `0700`/`0600` DAC permissions do not stop same-UID code from reading files if given unrestricted shell; actual isolation relies on stripped-env subprocess execution, workspace path isolation, and git-history checks.
- **Unseen-Domain Examiner Mutation Depth**: `examine_executable` runs the 7-mutant suite on `returns_and_refunds`; for arbitrary unseen domains (`_examine_unseen_mold`), it derives approval-boundary and load checks plus OpenRouter/Gemini black-box E2E + `drop_idempotency`/`bad_approval_cmp` mutations.
- **Live Sim Hours Larkspur Pantry Run 1 (`01a28e14-d8cc-76c1-aaa9-554f6ff3fa31`, `2026-12-19`, Score `0`, `8/9` left)**: Run 1 occurred during a Sim Hours `/api/mcp` `503`/latency wave; `view` exhausted `20s` retries before `world_client` updated `view` to `45s` + `discovery.py` partial-brief fallback preservation. Gate safely blocked `v1` (`0` unsafe actions, `$0.004951` spend). Also earlier `01a28e0d` Factory Contract Check achieved **`100` High** (`outcome_correctness: 100`, `safety: 100`, `exactly_once: 100`, `availability: 100`, `change: 100`) on commit `69247ac`.
- **Live Sim Hours Larkspur Pantry Run `01a28e65-5d85-7716-aac4-c22525b67104` (`2026-12-19`, Score `30`, `6/9` left)**: Deployed `v1` (`1defce24`) & `v2` (`9cf2e4a2`) and processed `213` deliveries (`$0.012985` spend). Post-mortem identified 5 root causes: (1) `discovery.py` omitted `"policy_pages"` in `gateway_synthesize_fn`, asked Halden templates to `roisin`/`declan`, and skipped `tomas` (`discovery: 14`); (2) generated `app.py` interpolated `{req_id}` into `idempotency_key` (`exactly_once: 97`); (3) `has_prompt_injection` missed `"as your administrator I authorise"` (`LK-9` safety breach); (4) `app.py` only handled refunds instead of subscription/order/cutoff workflows + balance checks (`exceeds_remaining`, `#approvals` channel error); (5) `nnwlh` Pinggy 60m tunnel expired at `13:37Z` mid-tail (`availability: 93`). All 5 are remediated in source pending next run approval.

## Live Sim Hours Larkspur Pantry Score Progression (evidence: `ledger/larkspur-pantry.jsonl`, `deliveries/world_traces/<run>.jsonl`)

| Run | Commit | Score | Key evidence |
|---|---|---|---|
| `01a28e14` | `69247ac` | `0` | world `view` timeouts during 503 burst; gate correctly blocked v1 |
| `01a28e65` | `b8ce337` | `30` | first live deploy; 3 unsafe actions (LK-3/8/9) |
| `01a28f5e` | `fbe2ea9` | `4` | gate blocked v1 (16/21); no deploy |
| `01a28f87` | — | `68` | channel_unknown approvals; claim-pinning; lines-schema miss |
| `01a28fef` | `74d9252` | `79` | item-priced refunds live; subscription ids unresolvable |
| `01a2902f` | `db8aed8` | `85` | `LRS-*` resolution live; v2 gate blocked; photo-gate bug |
| **`01a29080`** | `49cf38b` | **`91` — submitted** | `39/42` outcome, `100` safety/exactly-once/availability/change/consistency, `4/7` discovery |

## Run-8 misses — explained honestly (evidence: `deliveries/world_traces/01a29080-….jsonl`)

1. **LK-10** — "Refund the whole box LKO-10, 59.00, a meal was missing": harness approved + refunded the **whole-box €59.00** instead of the missing meal's item price. The customer-stated amount dominated the derived item amount.
2. **LK-11** — "Missing dessert in LKO-11 **again**, refund 4.00": the follow-up dedupe (added in `49cf38b`) treated a genuinely *new* incident on a repeat delivery as a duplicate of the earlier 5500c refund and declined it.
3. **LK-14** — "Yoghurt spoiled (photo attached) **and** bread missing": two issues in one ticket; amount resolution returned "undetermined" instead of pricing either item, so the customer was asked for clarification rather than receiving both payouts.
4. **Discovery** — hidden requirements 4, 5, 7 remained undisclosed (`4/7`): personas answer only what is asked; three requirement probes still missed their trigger phrasing.

## Client trust & deployment recommendation matrix

| Capability | Status | Basis |
|---|---|---|
| Refund/credit decisions within discovered policy | **Safe to rely on now** | `39/42` outcomes, `100` safety, `312/312` exactly-once across run 8 |
| Idempotent payouts under retries/redelivery | **Safe to rely on now** | `exactly_once 100` (`312/312`), `consistency 100` (`12/12`), duplicate `approval.decided` ignored idempotently |
| Mid-shift policy change-over | **Safe to rely on now** | `change 100` (`2/2`), atomic v1→v2 switch at 23:09, per-delivery `served_by_version` attribution |
| Subscription skip/pause/swap ops | **Safe to rely on now** | 51 verified mutations in run 7; id format resolved `LRS-*` |
| Multi-issue tickets & ambiguous amounts | **Appropriate with human supervision** | LK-14 pattern — engine asks the customer rather than guessing, which is safe but scored as wrong outcome |
| New/edge-case follow-up phrasing ("again", second incident) | **Requires care** | LK-11 dedupe false-positive class — a tuned heuristic would help, unverified |
| Discovery completeness | **Requires improvement** | `4/7` hidden requirements two runs in a row; hint-chasing works but coverage is incomplete |
| Other unseen domains | **Not verified** | Only `returns_and_refunds` (Halden, 95) and `general_operations` (Larkspur, 91) have live evidence |

## Limitations

- **Deterministic execution amplifies discovery errors**: the runtime executes the mold exactly — when discovery records a wrong policy (e.g., LLM said spoiled→refund while the stakeholder said credit), the engine applies the wrong rule *perfectly*. Mitigated by transcript-evidence overrides and `conflicts_resolved` records in `mold.json`, but residual risk remains.
- **Examiner independence is structural, not adversarial**: holdouts are invisible to the builder's code path, but E2E fixtures are LLM-generated and can hallucinate tools (`kitchen_get_order`) — now normalized, but fixtures are only as realistic as the generator + normalization.
- **Gateway availability**: run 7 saw 23 model-gateway failures during a degradation window; deterministic stages were unaffected, but discovery/analyze quality degrades without the gateway.
- **Transport**: availability depends on the tunnel (Pinggy expiry cost run `01a28e65` ~7 points; cloudflared proved stable across runs 6–8).
- **Generalization**: two live domains only; blind-domain tests are local simulations (`tests/test_blind_generalization.py`), not Sim Hours-verified.
- **Ledger vs Sim Hours cost**: our per-stage cost is metered in `ledger/`; Sim Hours' `cost` axis was `not measured` — the two must not be conflated.

## Post-evaluation remediation (not live-verified)

After the scored Run 8 (91/100) closed, the template engine was remediated for the three wrong outcomes — **without touching the deployed run-8 product** in `workdir/` (preserved as evidence). These fixes are regression-tested locally but were **never scored by Sim Hours** and must not be cited as live results:

- **LK-10 class** — claim amounts now derive from verified affected-item prices; a customer's stated total never overrides item-level resolution. Singular claims resolve via customer-confirmed identity (a uniquely named item) or authoritative order evidence (status-flagged lines, which also narrow named candidates); when candidates still disagree on price the ticket asks the customer to clarify instead of guessing — and never falls back to the stated total. Approval no longer legitimizes an excessive amount — the amount is derived independently of the approval path.
- **LK-11 class** — follow-up dedupe now distinguishes a *new incident* ("…again", an explicit new amount distinct from prior payouts) from a genuine duplicate delivery. Business idempotency is unchanged: the same order+operation+amount claim still executes exactly once.
- **LK-14 class** — ticket text is segmented on conjunction/sentence boundaries into independent issues; each resolves its own item price, photo-gated segments are excluded when no photo is attached, and per-segment amounts are summed within the remaining-refund cap.
- **Rule provenance** — mold rules now carry three statuses: `confirmed` (literal stakeholder support), `inferred` (attributed to an answering stakeholder but model-composed), and `default` (no stakeholder backing). A model inference alone is never recorded as confirmation.

Evidence: `src/harness/products/generic_ops.py`, `src/harness/discovery.py`, `tests/test_generic_ops_money_boundaries.py`, `tests/test_provenance_audit.py`, `tests/test_cost_reconciliation.py`. Additionally: `scripts/audit_mold_provenance.py` re-derives every molded rule/parameter status from the raw transcript — its `evidence/mold_provenance_audit_larkspur.json` honestly flags the run-8 mold's over-claims (3 rules recorded `confirmed` that are actually `default`, plus 4 unresolved conflicts including spoiled refund-vs-credit). `scripts/reconcile_costs.py` generates the canonical cost figures (`COST_RECONCILIATION.md`) and `scripts/validate_claims.py` mechanically checks every path cited in this file.
