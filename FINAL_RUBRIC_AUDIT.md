# Final Rubric Audit

Remediation status against the second-round grading criticisms. Basis: local repo at HEAD, run-8 submission `01a29080-46d4-7654-889d-d90d97c58b38` (91, High).

## A. Discovery and molds — remediation done

- Every learned parameter without transcript/request-text evidence now lands in `explicit_defaults` with `status`, `provenance`, `reason`, `risk` (`discovery.py::_compile_mold`, post-merge pass). Rules synthesized without stakeholder backing get `status="default"` + a `rule:<id>` default entry.
- Transcript-vs-model conflicts are recorded in `conflicts_resolved` (e.g., `spoiled_photo_outcome`: model `refund` → transcript `credit`).
- Confirmed-vs-default example: Larkspur R1–R3 `[CONFIRMED]` (sourced to run-8 transcript) vs `policy_facts.delivery_days`/`intent_approval_limits`-style entries marked `default` when unevidenced.
- Remaining honest gap: discovery `4/7` (requirements 4, 5, 7 undisclosed) — stated in CLAIMS.md and RESULTS.md.
- Evidence: `discovery.py`, `mold.py` (MOLD.md renders status/provenance/risk), `evidence/product_repos/*/mold_HEAD.json`.

## B. Build and traceability — remediation done (was 1/5)

- Real paths established: issues in `workdir/products/<pid>/ISSUES.jsonl` (tracked mirror `evidence/product_repos/<pid>/ISSUES.jsonl`), commits in product repos (mirror `git-log.txt`), releases in `RELEASES.md`, gate verdicts in `examiner_vault/`, stage records in `ledger/`.
- Full chain verified mechanically by new `scripts/validate_traceability.py` — **ok: true** over all 18 release rows; complete worked traces for Halden run 3 and Larkspur run 8 in `TRACEABILITY.md`.
- Honest gaps documented (not fabricated): Halden runs 1–2 commits live in preserved archive repos (`tmp/` untracked; commit lists mirrored into `evidence/`); pre-fingerprint ledger rows have no commit linkage; product repos are local/`SIMHOURS_GIT_REMOTE`, not the harness repo; `HARNESS_GITHUB_TOKEN` mode exists in `git_ops.py` but was not configured.
- Friday-gate check: all release timestamps ≥ `2026-12-18T06:00Z` (enforced by validator + `git_ops.check_friday_timestamp_gate`).

## C. Checks and gate — remediation done

- `CHECKS_AND_GATE.md`: coverage matrix from real `holdout_v2.json`/`verdict_v2.json`; `EX-E2E-4` explained end-to-end **including what it misses**; real blocked release (run 7 v2, `17/23`, gate-blocked) vs successful release (run 8 v2, `23/23`); mutation evidence (`2/2` larkspur, `10/10` halden); Z3 scope stated precisely; synthetic-vs-live distinction explicit; same-UID isolation limits admitted.

## D. Deployment and traffic — preserved 5/5

- No changes to the deployment subsystem. Live change-over documented (v1 `4cc4be4f` → v2 `ad1dc802`, 9 s to first v2 delivery, `served_by_version` attribution, pending-approval survival across the flip). Run-8 evidence: 312/312 availability, 312/312 exactly-once, 12/12 consistency, 2/2 change.

## E. Routing and cost — remediation done

- `ROUTING_EVIDENCE.md`: real stage-by-stage routing from `ledger/larkspur-pantry.jsonl` — the `examine`→`gemini-3-flash-preview` choice (tier floor + distinct-from-builder) with measured tokens/cost/latency; ~$0.0125 run-8 model spend; mock benchmark labeled counterfactual; Sim Hours `cost: not measured` kept distinct.

## F. Claims — remediation done

- `CLAIMS.md`: full score progression (0, 30, 4, 68, 79, 85, 91) with evidence links; three run-8 misses explained with real ticket IDs and root causes; trust/recommendation matrix; deterministic-execution, examiner, gateway, transport and generalization limits disclosed; every claim cites a file.

## G. Explaining the code — remediation done

- `INTERVIEW_SOURCE_OF_TRUTH.md` rewritten against the final commit: all 8 topics with real paths, real IDs, real figures, one limitation each, and "avoid" notes for prior interview mistakes.

## Known unresolved limitations

1. Discovery `4/7` — hidden requirements 4/5/7 undisclosed; trigger-phrasing coverage incomplete.
2. Three wrong outcomes (LK-10 whole-box, LK-11 dedupe false-positive, LK-14 multi-item) — **post-evaluation remediation** landed in the template engine (`src/harness/products/generic_ops.py`: verified item-priced claim amounts, new-incident vs duplicate distinction, multi-issue segmentation with refund-cap enforcement) with regression tests in `tests/test_generic_ops_money_boundaries.py`. The deployed run-8 product in `workdir/` is preserved untouched; these fixes are **not live-verified** — never scored by Sim Hours.
3. Run-1/2 product commits exist only in local archives + evidence mirrors.
4. Product repos are not pushed to GitHub (bot token not configured); the harness repo carries mirrors in `evidence/`.
5. Gate checks are synthetic mocks; only two domains have live verification.
6. `workdir/harness.db` lags the canonical jsonl for 19 webhook deliveries and 20 pre-fingerprint ledger rows (documented in TRACEABILITY.md; `audit_evidence.py` reports them as warnings).
