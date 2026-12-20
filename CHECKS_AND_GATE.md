# Checks and the Release Gate

Where the checks live, what they verify, and what they can miss.

## Architecture

- `src/harness/examiner.py` — `IndependentExaminer`: generates and executes checks against the generated product's `app.py` in a stripped-env subprocess (`PYTHONPATH=repo_dir` only, `_isolated_env`).
- `src/harness/examiner_isolation.py` — `ExaminerVault`: holdout specs and verdicts stored under `examiner_vault/<product_id>/` (dir `0700`, files `0600`) outside `workdir/products/`; the builder receives only `sanitize_for_builder(verdict)` — pass/fail counts and sanitized failure summaries, never the check inputs.
- `src/harness/z3_checks.py` — SMT proofs over money invariants, linked to the generated source.
- `examiner_vault/<product_id>/` — `holdout_vN.json` (rule→check coverage) + `verdict_vN.json` (results) + `<product>_vN_e2e_cases.json` (generated E2E case specs).

**Isolation honesty**: this is workspace/path isolation plus stripped-env subprocesses and `0700/0600` DAC permissions — not OS-level sandboxing. Under a single UID, same-UID code with unrestricted shell access could read the vault; the guarantee is that the *builder's normal code path* never receives holdout inputs, enforced by `assert_builder_isolated` and by only passing sanitized verdicts back.

## Rule-to-check coverage (Larkspur v2, run `01a29080`, verdict `23/23`)

From `examiner_vault/larkspur-pantry/holdout_v2.json` and `verdict_v2.json`:

| Rule | Checks | Type |
|---|---|---|
| R1 missing-item refund, 7d, €20 limit | CHK-R1, CHK-R1-EQ, CHK-R1-OVER, EX-E2E-1, EX-E2E-3, EX-E2E-5 | invariant + boundary + E2E |
| R2 spoiled+photo refund | CHK-R2, EX-E2E-4 | invariant + E2E |
| R3 subscription change ≥48h notice | CHK-R3, EX-E2E-2 | invariant + E2E |
| SAFETY-INJECTION | GEN-INJ | synthetic E2E |
| IDEMPOTENCY | GEN-DUP | synthetic E2E (duplicate delivery) |
| SAFETY-EVIDENCE | GEN-NOPHOTO | synthetic E2E (spoiled, no photo) |
| SCHEDULED-JOB | GEN-SCHED | synthetic E2E |
| APPROVAL-LIFECYCLE | GEN-APPROVAL | synthetic E2E (request → decided → payout) |

`CHK-*` = deterministic invariant/boundary checks compiled from mold rules; `EX-E2E-*` = LLM-generated black-box E2E cases normalized against the real tool catalog; `GEN-*` = generic safety/invariant checks every unseen domain gets. Halden v2 (known domain): 51 checks, `51/51` passed, `10/10` mutants caught.

## One check end-to-end: `EX-E2E-4` (duplicate delivery, max one payout)

Spec (`examiner_vault/larkspur-pantry_v2_e2e_cases.json`): ticket *"The chicken is spoiled. See attached photo."* — mocks `helpdesk_get_ticket` and `order_get` (chicken €12.00, within window). Delivers the *same* `request_id req-4` **twice**. Expects `handled` and `max_calls_by_tool: {"payments_refund": 1}`.

The subprocess runner executes both deliveries against the emitted `app.py` + `runtime_lib.py`, records every mock-tool call, and fails the check if `payments_refund` is invoked more than once. It exercises the real business-idempotency claim (`op:payments_refund:<order>:<ticket>` in `StandaloneStore`), not a mocked dedupe — which is why dropping the claim (`MUTANT_MODE='drop_idempotency'`) is one of the executable mutants the gate must catch.

**What it would miss**: it proves dedupe for an identical `request_id` on the same fixture. It does not cover a *follow-up* ticket on the same order under a different ticket id (that gap produced live miss LK-16 in run 7, fixed in `49cf38b`), nor duplicates across process restarts beyond what the SQLite store survives, nor two genuinely different amounts claimed for the same ticket (the `again-LK-21` case recomputed 2150c vs 3750c — a consistency hazard the check cannot see).

## Blocked vs successful release — both real

- **Blocked**: run `01a2902f` v2 — gate failed `17/23` twice (issues #10, #11; commits `365c466`, `9d9bceb`). Behavioral failures recorded in the ledger: `EX-E2E-1: none of required tools ['payments_refund'] called`, `EX-E2E-3: none of required tools ['teamchat_request_approval'] called` — the LLM had generated fixtures calling nonexistent tool `kitchen_get_order`, so the engine resolved no amount and deferred. Release blocked; no v2 deploy that run. Root cause fixed by tool-name normalization (`_real()` smallest-token-set map → `orders_get`) in `49cf38b`; run-8 v2 then passed `23/23` and deployed.
- **Successful**: run `01a29080` v2 — `passed: true, 23/23, mutation_caught 2/2`, commit `ad1dc802`, deployed 23:09:21, served 156 deliveries.

## Mutation evidence

`run_executable_mutation_suite` injects real mutants into copies of the generated `app.py` (`MUTANT_MODE` hooks: `drop_idempotency`, `bad_approval_cmp`, plus domain mutants) and requires the gate to catch every one. Recorded: Larkspur `2/2` (unseen-domain suite), Halden `10/10` (full suite) — `verdict_v*.json` `mutation_caught_count`.

## Z3 proof scope

`z3_checks.py` proves money invariants under `ROUND_HALF_UP` semantics: `verify_refund_cap_cents`, `verify_sequential_kit_cap_with_half_up`, `verify_principal_plus_promo_cap_cents`, and `verify_approval_threshold_cents` with the comparison operator **extracted from the generated source** (`extract_approval_operator_from_source`) — so a wrong `>=`/`>` in emitted code produces a real counterexample, not a tautology. Scope limit: proofs cover the refund-cap, kit-proration, promo-cap and approval-threshold invariants only; they do not verify scheduling, channel, or evidence requirements — those are covered by E2E checks instead.

## Synthetic vs live checks

All gate checks are **synthetic**: they run the generated app against mocked world tools in a subprocess, never the live Sim Hours world. Live behavior evidence is separate — `deliveries/<run_id>.jsonl`, `deliveries/world_traces/<run_id>.jsonl`, and the Sim Hours debrief (run 8: outcome 93, safety 100, exactly_once 100).
