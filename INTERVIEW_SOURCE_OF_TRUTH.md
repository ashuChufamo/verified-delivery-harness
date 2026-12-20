# Interview Source of Truth

*Verified against commit `49cf38b` + the remediation commit on top of it. Every figure below comes from a referenced artifact — no invented IDs.*

## 1. Stakeholder discovery and explicit defaults

- **Source**: `src/harness/discovery.py` — `DiscoveryEngine.discover()` → `_compile_mold()`; transcript stored per Q&A as `QAProvenance` (person, question, answer, `conversation_ref`).
- **Mechanism**: `_learn_parameters` extracts parameters from request text + transcript; anything not extracted is appended to `explicit_defaults` with `field`/`value`/`reason`. After the LLM-analysis merge and a deterministic transcript scan, `_compile_mold` now records an `explicit_defaults` entry (with `status`, `provenance`, `reason`, `risk`) for **every** `policy_facts` key with no backing in the stakeholder transcript or client request text — e.g., `policy_facts.delivery_days`, `cutoff_overrides`, `intent_approval_limits`. Rules carry three statuses — `confirmed` (the attributed stakeholder's answer literally shares the rule's terms/numbers), `inferred` (attributed stakeholder answered, but the rule content is model-composed), `default` (no stakeholder answer at all). Non-confirmed rules get a `rule:<id>` entry in `explicit_defaults`; a model inference alone is never recorded as confirmation.
- **Concrete records**: Larkspur run-8 mold — rules R1/R2/R3 `[CONFIRMED]`, sourced to `conversations/larkspur-pantry_01a29080-….jsonl#Q*` (`evidence/product_repos/larkspur-pantry/mold_HEAD.json`). Halden R11 `[CONFIRMED]`, sourced to Rosa's escalation answer (`conversations/halden-trail_01a27f05-….jsonl`).
- **Conflict override**: when the transcript says "store credit"/"credit note" but the model inferred refund, `policy_facts.spoiled_photo_outcome` is forced to `credit` **and** a `conflicts_resolved` entry records model value → resolved value → basis.
- **Limitation**: transcript regex evidence is phrase-based; a stakeholder could confirm a fact in words the scanner doesn't match, leaving a true confirmation mislabeled "default".
- **Honest score note**: run-8 discovery surfaced `4/7` hidden requirements (reqs 4, 5, 7 undisclosed).
- **Avoid**: claiming all rules are confirmed — for unseen domains several params are legitimately defaults; say so.

## 2. One real commit traced end-to-end

Commit `ad1dc8024fc835571fdfe5a2f292b4127e8166df` in product repo `workdir/products/larkspur-pantry` (mirror: `evidence/product_repos/larkspur-pantry/git-log.txt`):
- Message: `Implement larkspur-pantry v2 (version v2) [issue #13] [run:01a29080-46d4-7654-889d-d90d97c58b38] [order:larkspur-change-1]`
- Author: `verified-delivery-bot <bot@verified-delivery.local>` (set via `git_ops.py` per-commit `-c user.name/user.email`)
- Issue #13: `evidence/product_repos/larkspur-pantry/ISSUES.jsonl` — `[v2] change: Larkspur Pantry (implement)`, run_id matches.
- Build stage: `implement` in `ledger/larkspur-pantry.jsonl` (issue_number 13, `$0`, deterministic template emit).
- Gate: `examine_and_gate` ledger row `passed`, `23/23`, `release_fingerprint.product_git_sha = ad1dc802`, `harness_git_sha = 49cf38b`, `engine_parity: true` → `examiner_vault/larkspur-pantry/verdict_v2.json`.
- Release + delivery: `RELEASES.md` row `2026-12-19T23:09:21Z`; 156 deliveries `served_by_version=v2`.
- **Limitation**: issue numbering restarts per run inside a single product repo — `#13` is unique only together with its run_id.
- **Avoid**: presenting product commits as harness-repo commits; they live in `workdir/products/<pid>` (mirrored under `evidence/`).

## 3. One examiner check, its rule, and what it can miss

- **Check**: `EX-E2E-4` in `examiner_vault/larkspur-pantry_v2_e2e_cases.json` — two identical deliveries of a spoiled-chicken ticket; asserts `payments_refund` called **≤1** (`max_calls_by_tool`), exercising the real business-idempotency claim, not a mock.
- **Rule**: R2 (spoiled item + photo → refund) + the generic idempotency invariant.
- **Runner**: `examiner.py` `_run_cases_batch_in_subprocess` — stripped env, `PYTHONPATH=repo_dir`, mock world tools, `practice_reset` between money repeats.
- **What it misses**: identical-`request_id` dedupe only. A *different* ticket on the same order (run-7's LK-16 double-pay) and a recomputed different amount on redelivery (`again-LK-21` 2150c vs 3750c) are outside its scope.
- **Mutant link**: `MUTANT_MODE='drop_idempotency'` removes the claim — the gate must catch it (`mutation_caught: 2/2` larkspur, `10/10` halden).
- **Avoid**: presenting gate checks as live-world verification — they are all synthetic mocks.

## 4. One live change-over and an in-flight delivery

- Run `01a29080`, 2026-12-19: `larkspur-change-1` arrived ~23:08 UTC; v2 built (`ad1dc802`), gated `23/23`, deployed 23:09:21. `deliveries` table: 164 rows `served_by_version=v1`, 156 `v2`; first v2 delivery `LR-90` at 23:09:30 — **9 s** after release.
- **Mechanism** (`runtime_manager.py` `BlueGreenRuntimeManager`): new version is health-checked, then `active_version` pointer flips atomically; requests arriving during the switch are attributed to whichever version held the pointer at dispatch — none are dropped (run-8 `availability 312/312`).
- In-flight example: `again-LK-21` deferred under v1 (`ap_5`), and its `approval.decided` webhook still executed `payments_refund` under the pending-approval record — approvals stored *with* their payout intent survive the version flip.
- **Limitation**: pending approvals requested under v1 rules resolve under v1's stored intent even after v2 is live (correct but worth stating).

## 5. One routing decision with ledger-backed measurements

- `examine` stage, run-8 v2: selected `gemini-3-flash-preview` (tier ≥2 floor **and** distinct-from-builder), 3361+2229 tokens, `$0.00837`, 16.4 s — vs the cheaper `gemini-3.1-flash-lite-preview` used for `discover`/`analyze` ($0.0003–0.0006/call) which is below the examine floor. Evidence: `ledger/larkspur-pantry.jsonl`; policy in `router.py:route_stage`.
- Whole run-8 spend ≈ `$0.0125` over 8 metered calls; deterministic stages logged `$0`.
- **Avoid**: citing the mock-gateway benchmark as live cost (it's labeled local in RESULTS.md), or conflating our ledger spend with Sim Hours' unmeasured `cost` axis.

## 6. Client-facing claims and limitations

See `CLAIMS.md` trust matrix. Headlines: safe now — policy refunds, idempotent payouts, change-over, subscription ops; supervision advised — multi-issue tickets, novel follow-up phrasing; unverified — other unseen domains. Fundamental limit: deterministic runtime executes whatever the mold says, so a wrong discovered policy is applied perfectly.

- **Claim-amount derivation** (post-evaluation remediation, `generic_ops.py::_order_claim_amount`): precedence is verified item price → customer-stated amount → whole-order balance. An item resolves via customer-confirmed identity (uniquely named) or authoritative order evidence (status flags, which also narrow named candidates); if candidates still disagree on price the engine asks the customer to clarify — a stated total never fills the gap and approval never legitimizes an excess. Not live-verified; run-8 evidence is untouched.

## 7. Factory → live-product architecture

`server.py`/`relay.py` (signed webhooks) → `pipeline.py` (orchestrates) → `discovery.py` (interviews → transcript) → `unseen_llm.py`/`prose_compiler.py` (+ `mold.py`) → `builder.py` (emits standalone `app.py`/`runtime_lib.py`/`mold.json`) → `examiner.py` gate → `git_ops.py` (issue + commit + release) → `runtime_manager.py` blue-green slot serves live deliveries via emitted `generic_ops.py` engine → `world_client.py` (retries, idempotency keys) → `db.py`/`StandaloneStore` (claims, dedupe). Evidence: `deliveries/`, `conversations/`, `ledger/`, `examiner_vault/`, `RELEASES.md`, `evidence/product_repos/`.

## 8. Why deterministic runtime vs model-assisted factory

The money path is deterministic + idempotent → auditable, testable against the real artifact, no LLM variance in live decisions. All model-assisted work is front-loaded into the factory (build-time only). Trade-off (verified): the engine executes a wrongly-discovered policy *perfectly* — live quality is bounded by mold fidelity; mitigations are transcript-evidence overrides, explicit defaults, and the examiner gate.
