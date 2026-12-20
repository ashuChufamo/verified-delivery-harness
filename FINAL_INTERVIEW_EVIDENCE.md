# Final Interview Evidence Sheet

Every number below is pulled from checked-in artifacts (`evidence/cost_reconciliation.json`, `examiner_vault/`, `evidence/mold_provenance_audit_*.json`, `deliveries/`, `ledger/`). Submitted run: **`01a29080-46d4-7654-889d-d90d97c58b38`** (Larkspur Pantry, 91/100), harness commit `49cf38b`. This sheet commit: see `git log -1`.

## 1. Why the factory is separate from the deterministic runtime

30s: The money path is small and deterministic — every live delivery is decided by emitted code with idempotent claims, so it's auditable and reproducible. All probabilistic work (persona interviews, LLM policy compilation) runs once in the factory at build time and can never sit in a live delivery path.

- Implementation: `src/harness/pipeline.py` (orchestration) vs `src/harness/products/generic_ops.py` (emitted deterministic engine).
- Evidence: `deliveries/01a29080-….jsonl` — 320 deliveries, `served_by_version` attributed, zero LLM calls in the delivery path (ledger `deterministic-runtime` rows only for `deploy`/runtime).
- Limitation: the product executes whatever the mold says — a wrong discovered policy is applied *perfectly* (run-8 `spoiled_photo_outcome` conflict is the concrete instance).

## 2. How a stakeholder statement becomes a mold rule

30s: `discovery.py` interviews personas (`ask_person`), records Q&A as `conversations/<product>_<run>.jsonl`, then `_compile_mold` merges LLM analysis + a deterministic transcript scan into `mold.json`. Each rule gets `source_stakeholder` + `source_conversation_ref` and a status: `confirmed` (literal stakeholder support), `inferred` (attributed but model-composed), `default` (no answer).

- Implementation: `src/harness/discovery.py::_compile_mold`, `rule_evidence_status`, `fact_evidence_patterns`.
- Concrete example: aoife (accounts) — *"Spoiled items get store credit for the meal, and only with a photo"* → `policy_facts.photo_required_issue_types` + the spoiled-outcome rule. The model had inferred `refund`; the transcript override wrote `conflicts_resolved` (post-`49cf38b` molds).
- Evidence: `evidence/mold_provenance_audit_larkspur.json` — recomputes every entry's status from the transcript.
- Limitation: the run-8 mold artifact itself was generated before the provenance code — its `explicit_defaults` is empty and its rules say `confirmed`; the audit flags all 16 over-claims rather than rewriting history.

## 3. How inferred defaults and conflicts are represented

- `explicit_defaults[]` entries: `field`, `value`, `status` (default/inferred), `provenance` (llm_analysis/prior_mold/builtin_fallback), `reason`, `risk`.
- `conflicts_resolved[]`: `field`, `model_value`, `resolved_to`, `basis` — e.g., `spoiled_photo_outcome: refund → credit`, basis "stakeholder transcript explicitly mentions store credit".
- Audit statuses: `confirmed | inferred | default | unresolved_conflict` with `conflicting_evidence`, `resolution_rationale`, `confidence`, `limitation` per entry (`scripts/audit_mold_provenance.py`).
- Real conflicts found in the run-8 mold (audit): `spoiled_photo_outcome` (credit vs refund), `delivery_days` (transcript Tue/Thu/Sat vs mold 7 days), `cutoff_overrides` (declan Tue 18:00 vs mold Tue 12:00 + missing two entries), `min_notice_hours` (declan: "the 48 hours page is out of date" vs mold 48).
- Limitation: audit evidence-matching is token/regex-based; a stakeholder can confirm in words the patterns miss → mislabel a true confirmation as inferred.

## 4. How one issue links to a commit, check, release and delivery

30s: Issue #13 `[v2] change: Larkspur Pantry` (run `01a29080`, order `larkspur-change-1`) → commit `ad1dc8024fc835571fdfe5a2f292b4127e8166df` authored `verified-delivery-bot` with `[issue #13] [run:…] [order:larkspur-change-1]` refs → gate verdict `23/23` + `2/2` mutants → ledger `examine_and_gate` `release_fingerprint` `{harness_git_sha: 49cf38b, product_git_sha: ad1dc802, mold_hash}` → `RELEASES.md` 23:09:21Z → 156 deliveries with `served_by_version=v2` + matching fingerprint.

- Evidence: `evidence/product_repos/larkspur-pantry/{ISSUES.jsonl,git-log.txt}`, `examiner_vault/larkspur-pantry/verdict_v2.json`, `ledger/larkspur-pantry.jsonl`, `TRACEABILITY.md`.
- Validation: `scripts/validate_traceability.py --root .` — run-8 v2 chain: all six hops `verified`, `linked_deliveries=156`.
- Limitation: Halden runs 1–2 lack fingerprint/delivery linkage (pre-fingerprint era) — listed under `gaps`, not fabricated.

## 5. How the examiner remains independent

- `examiner_vault/<pid>/` holds holdout specs + verdicts (`0700`/`0600`), outside `workdir/products/`; the builder receives only `sanitize_for_builder(verdict)` — counts + sanitized summaries, never check inputs; `assert_builder_isolated` enforces it.
- `examine` stage routes to a **different model than the builder's** (`router.py` `prefer_distinct_from`); run-8 examine used `gemini-3-flash-preview` while build used `gemini-3.8-flash`.
- Limitation: workspace/path isolation, not OS sandboxing — same-UID code could read the vault; the guarantee covers the builder's normal code path.

## 6. How the gate reaches its promote/reject decision

- `verdict.passed = (len(failures)==0)`; failures = any deterministic `CHK-*` failure + strict E2E failures (`forbidden tool`, ` > max `, `status `, `CRASH`, `PARSE`) + `e2e_pass==0` or `e2e_pass/e2e_tot < 0.70`.
- Non-strict failures above 70% are advisory; mutation catch is *measured* (metadata) not blocking.
- Fail → bounded repair → re-gate; still failing → `Gate blocked release` exception, deploy never runs, v1 keeps serving.
- Real examples: blocked run `01a2902f` v2 (17/23, hallucinated `kitchen_get_order` fixtures); passed run `01a29080` v2 (23/23).
- Test: `tests/test_discovery_and_examiner.py::test_real_release_gate_blocks_broken_app_and_supports_repair` → `state=failed`, zero releases.
- Limitation: checks are synthetic mocks — a live-only schema surprise can still slip through (run 5's `lines` schema case).

## 7. What one check verifies — and cannot verify

`EX-E2E-4` (idempotency): delivers the identical spoiled-ticket `request_id` twice against the real emitted `app.py`; asserts `payments_refund` ≤1 via `StandaloneStore` business-idempotency claim. Verifies exactly-once under identical redelivery. Cannot verify: different-ticket duplicates on the same order, recomputed-different amounts on redelivery (`again-LK-21` 2150c vs 3750c), restart durability beyond SQLite.

## 8. Exact live cost and call-count reconciliation

From `evidence/cost_reconciliation.json` (generated, `--check` passes, stage/model/run totals reconcile):

- Run-8 `01a29080`: **16 calls, $0.01250 actual**, 17,731 prompt + 5,621 completion tokens, ~157.9s total latency. Per stage: `discover` 4 calls/$0.00068, `analyze` 2/$0.00109, `examine` 2/$0.01072, `analyse_mold`+`implement`+`examine_and_gate`+`deploy` $0.00 (deterministic). Deliveries: 320 → **$0.000039 per successful delivery**.
- All products/runs: 176 calls (161 ok / 15 failed / 24 retried), **$0.08349**, `unpriced_calls` 0 — no cost is estimated, only recorded.
- Provider alternation: 4 `provider:openrouter` `examine` calls (`anthropic/claude-haiku-5.5`); zero true retry-fallbacks recorded.
- Limitation: Sim Hours' own `cost` axis was `not measured` — our ledger spend ≠ their axis; mock-benchmark savings are labeled counterfactual in RESULTS.md.

## 9. How safe V1→V2 switching works

- `runtime_manager.deploy_candidate` deploys v2 only after `verdict.passed` + health check; `RELEASES.md` + `record_release(make_live=True)` flip the active slot atomically; in-flight deliveries keep their serving version.
- Evidence: run-8 v1 `4cc4be4f` served 164 deliveries → v2 `ad1dc802` live at 23:09:21Z → 156 deliveries under v2, every row carrying `release_fingerprint`. In-flight example: `again-LK-21` deferred under v1; its `approval.decided` payout executed under the stored pending-approval record post-flip.
- Sim Hours axes: change-over 100 (2/2), availability 100 (312/312), exactly-once 100, consistency 100.
- Limitation: approvals already deferred keep their v1-era payout intent by design.

## 10. How the trust matrix distinguishes verified from unverified

`CLAIMS.md` matrix: each capability row = status (`Safe to rely on now` / `Appropriate with human supervision` / `Requires care` / `Requires improvement` / `Not verified`) + basis cell citing run evidence. `scripts/validate_claims.py` mechanically checks every cited path exists and every matrix row has status+basis (13 refs checked, verdict ok). Post-evaluation remediation is explicitly labeled *not live-verified*; run-8's 91/100 evidence is preserved untouched.
