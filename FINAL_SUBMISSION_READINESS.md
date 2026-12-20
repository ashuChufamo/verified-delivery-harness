# Final Submission Readiness

Commit: see git log — this file is committed with the remediation.

## Rubric table

| Rubric | Previous | Fix implemented | Verification command | Evidence | Remaining gaps | Est. readiness |
|---|---|---|---|---|---|---|
| Discovery & molds | 1/5 | `scripts/audit_mold_provenance.py` re-derives every rule/parameter status from the raw transcript with the same matching logic as the compiler (shared `DiscoveryEngine.rule_evidence_status` / `fact_evidence_patterns`); emits `evidence/mold_provenance_audit_{larkspur,halden}.json` with stakeholder, transcript ref, supporting quote, computed status (`confirmed/inferred/default/unresolved_conflict`), conflicting evidence, resolution rationale, confidence, limitation; `--strict` fails on over-claims. Forward fix already in `_compile_mold` (three-way rule status + `explicit_defaults` + `conflicts_resolved`) | `scripts/audit_mold_provenance.py --mold … --transcript …`; `pytest tests/test_provenance_audit.py` (6/6) | `evidence/mold_provenance_audit_larkspur.json`: honestly reports 16 over-claims in the run-8 mold — R1–R3 recorded `confirmed` but `policy_docs` never answered (computed `default`), `spoiled_photo_outcome` unresolved conflict (aoife: store credit vs molded refund), `delivery_days` (Tue/Thu/Sat vs 7-day mold), `cutoff_overrides` (Tue 18:00 vs molded 12:00 + 2 missing), `min_notice_hours` (transcript calls 48h "out of date"), plus 7 params lacking provenance records | The run-8 mold artifact itself predates the fix — its own fields stay unmodified as evidence; correction is demonstrated by the audit, not rewritten history. Discovery still scored 4/7 live | 4/5 |
| Build & traceability | 3/5 | `validate_traceability.py` extended to the full required chain — each trace now reports per-hop `verified`/`missing_link`: `issue_record`, `release_fingerprint`, `gate_verdict`, `examiner_checks`, `build_artifact`, `live_delivery_linkage`; missing hops go to `gaps` | `scripts/validate_traceability.py --root .` → `ok`, 0 errors | Run-8 v2: all 6 hops verified, `linked_deliveries=156` carrying `product_git_sha=ad1dc802`; Halden run-3 verified | Halden runs 1–2: 18 honest gaps (pre-fingerprint ledger, archived repos, no fingerprinted deliveries) — documented, not fabricated | 4/5 |
| Checks & gate | 3/5 | `CHECKS_AND_GATE.md` now carries the full per-check matrix (rule → source evidence → check ID → input → expected → observed → limitation, all builder-independent), the exact gate decision algorithm (`verdict.passed = len(failures)==0`, strict-E2E classes, 70% advisory floor, parity pre-check), and an explicit note that mutation-catch is measured not blocking | `pytest tests/test_discovery_and_examiner.py` — `test_real_release_gate_blocks_broken_app_and_supports_repair` proves broken artifact → `state=failed`, zero releases, v1 preserved | `examiner_vault/larkspur-pantry/{holdout_v2.json,verdict_v2.json}` (23/23, 2/2 mutants), run `01a2902f` blocked v2 (17/23) | Checks are synthetic mocks; no invalid-input fuzzing; conflict coverage partial | 4/5 |
| Deployment & traffic | 5/5 | Preserved — no changes | existing suite (idempotency, change-over) | run-8: change 100 (2/2), availability 100, exactly-once 100, consistency 100 | — | 5/5 |
| Routing & cost | 1/5 | `scripts/reconcile_costs.py` generates canonical `evidence/cost_reconciliation.json` + `COST_RECONCILIATION.md` from `ledger/*.jsonl`: per-run/stage/model attempted/completed/failed/retried, tokens (in/out/cached), actual vs estimated cost (never synthesized — `unpriced_calls` tracked), latency, deliveries, cost per delivery, routing decisions with `alternate_provider`/`fallback_provider` flags; `--check` enforces stage/model/run totals reconcile. RESULTS.md now cites generated figures | `scripts/reconcile_costs.py --root . --write-docs --check`; `pytest tests/test_cost_reconciliation.py` (7/7) | Run-8: 16 calls, **$0.01250**, 17,731+5,621 tokens, 157.9s, $0.000039/delivery. Grand total: 176 calls, $0.08349. 4 openrouter/claude-haiku alternate-provider `examine` selections; 0 retry-fallbacks | Sim Hours' own `cost` axis unmeasured — kept distinct; no controlled price comparison (labeled counterfactual) | 4/5 |
| Claims | 3/5 | `scripts/validate_claims.py` mechanically checks every backticked path in `CLAIMS.md`/`FINAL_INTERVIEW_EVIDENCE.md` exists (incl. `…` globs) and every trust-matrix row has recognized status + non-empty basis | `scripts/validate_claims.py --root .` → 36 refs checked, verdict ok | `CLAIMS.md` trust matrix + post-evaluation remediation section citing the audit/reconciliation artifacts | Matrix statuses are human-classified; validator checks structure, not semantics | 4/5 |
| Explaining the code | 3/5 | `FINAL_INTERVIEW_EVIDENCE.md` — 10 required topics, every figure pulled from generated artifacts (cost from `cost_reconciliation.json`, verdicts from `examiner_vault/`, statuses from provenance audit) | `scripts/validate_claims.py` covers its path refs | All 10 sections carry file/function, concrete example, exact numbers, limitation | Figures reflect this commit; rerun `reconcile_costs.py` if ledger grows | 4/5 |

## Test results

- `pytest tests/` — **107/107 pass** (94 prior + 6 provenance-audit + 7 cost-reconciliation).
- `scripts/validate_traceability.py --root .` — ok, 0 errors, 18 releases (verified hops for run-3 Halden + all fingerprinted runs; 18 documented gaps).
- `scripts/audit_evidence.py --root .` — ok, 0 errors (2 documented DB-mirror warnings).
- `scripts/reconcile_costs.py --root . --check` — ok, stage/model/run totals reconcile.
- `scripts/validate_claims.py --root .` — ok, 36 path refs verified.
- `scripts/audit_mold_provenance.py` — run-8 mold verdict `fail` **by design**: it reports the historical over-claims (the fix is the code + audit, not edited history).

## Known unresolved issues

1. The checked-in run-8 mold artifact still contains its original over-claims — intentionally preserved; the audit artifact documents the correct statuses. A new live run under current code would emit honest statuses, but no run has been launched (not authorized).
2. Discovery 4/7 live; three hidden requirements were never disclosed.
3. Three wrong-outcome classes remediated post-evaluation (unscored) — labeled in CLAIMS.md.
4. Halden runs 1–2 traceability gaps (archives only).
5. Gate checks are synthetic; live-only schema surprises can still slip.
6. `workdir/harness.db` lags canonical jsonl (19 webhook + 20 ledger rows; warnings).

## Regression risks

- Ambiguity→clarification change can decline to price claims earlier code paid at cheapest-unit — safe direction (asks instead of wrong payout) but changes single-issue behavior on multi-candidate orders.
- `rule_evidence_status` tightening means new molds may carry fewer `confirmed` rules — intentional.

## Assessment

Evidence-backed readiness: **~4.2/5 avg across rubrics** — D 5/5 solid; A/B/C/E/F/G materially strengthened with machine-checked artifacts. The honest ceiling is set by preserved historical evidence (run-8 mold over-claims now flagged rather than hidden, Halden archival gaps, synthetic-only gate checks). No fabricated, backdated or unsupported figures were introduced. **Not submitted — awaiting explicit approval.**
