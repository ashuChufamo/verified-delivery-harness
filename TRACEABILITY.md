# Traceability

How a Sim Hours order becomes a running product, with verifiable IDs at every hop.

**Chain**: Run ID -> order ID -> discovery record -> mold version -> implementation issue -> routed build stage -> examiner verdict -> product commit -> release -> delivery.

## Repository boundary

Two git repositories are involved and must not be conflated:

- **Harness repository** — this repo (`github.com/ashuChufamo/verified-delivery-harness`). Contains the factory source (`src/harness/`), tests, and *tracked evidence* (`ledger/`, `conversations/`, `deliveries/`, `examiner_vault/`, `evidence/`, `RELEASES.md`).
- **Generated product repositories** — one per client (`workdir/products/<product_id>/.git`, pushed to the configured `SIMHOURS_GIT_REMOTE`, locally `workdir/remotes/<product_id>.git`). Committed by identity `verified-delivery-bot <bot@verified-delivery.local>`. These are **not** commits in the harness repo. Because `workdir/` is gitignored, the essential records are mirrored into tracked `evidence/product_repos/<product_id>/` (`ISSUES.jsonl`, `git-log.txt`, `mold_HEAD.json`, `MOLD_HEAD.md`).

Every product commit message embeds its provenance: `(version vN) [issue #N] [run:<run_id>] [order:<order_id>]`.

## Verified trace — Larkspur Pantry run 8 (`01a29080-46d4-7654-889d-d90d97c58b38`, score 91)

| Step | Record | Verifiable at |
|---|---|---|
| Run + order | run `01a29080-46d4-7654-889d-d90d97c58b38`, order `larkspur-order-1` | `deliveries/01a29080-…jsonl`, `conversations/larkspur-pantry_01a29080-….jsonl` |
| Discovery record | 20 stakeholder Q&As logged with provenance refs (`#Q1`–`#Qn`) | `conversations/larkspur-pantry_01a29080-….jsonl` |
| Mold version | v1 mold `ebf93f928dc12376`, v2 mold `e374323ee430195d` (hashes from ledger release_fingerprint) | `ledger/larkspur-pantry.jsonl`; `evidence/product_repos/larkspur-pantry/mold_HEAD.json` |
| Implementation issue | issue **#12** `[v1] new_product: Larkspur Pantry (implement)`, run `01a29080-…` | `evidence/product_repos/larkspur-pantry/ISSUES.jsonl` (also `workdir/products/larkspur-pantry/ISSUES.jsonl`) |
| Routed build stage | `implement` stage, model `gemini-3.8-flash` (deterministic template path, `$0`, `70 ms`) | `ledger/larkspur-pantry.jsonl` |
| Examiner verdict | `passed: true, 14/14 checks, 2/2 mutants caught` | `examiner_vault/larkspur-pantry/verdict_v1.json`; ledger `examine_and_gate` row |
| Product commit | `4cc4be4f5b081cb17c774a8e258e011fc5b378bb` — `Implement larkspur-pantry v1 (version v1) [issue #12] [run:01a29080-…] [order:larkspur-order-1]` by `verified-delivery-bot` | `evidence/product_repos/larkspur-pantry/git-log.txt`; `workdir/products/larkspur-pantry` |
| Release | v1 row, time `2026-12-19T22:51:56Z` | `RELEASES.md` |
| Delivery | 164 deliveries attributed `served_by_version=v1` (first `LR-1` 22:52:10) | `workdir/harness.db` `deliveries.served_by_version`; `deliveries/01a29080-….jsonl` |
| Change order | `larkspur-change-1` at 23:09 → issue **#13** → commit `ad1dc8024fc835571fdfe5a2f292b4127e8166df` → gate `23/23` → v2 live 23:09:21 | same chain; `RELEASES.md` v2 row `2026-12-19T23:09:21Z` |
| Live deliveries under v2 | 156 deliveries `served_by_version=v2` (first `LR-90` 23:09:30) | `workdir/harness.db` |

## Verified trace — Halden Trail run 3 (`01a27f05-05e7-7466-920c-bbaf694cf962`, score 95)

| Step | Record |
|---|---|
| Run + orders | run `01a27f05-…`, `halden-order-1` + `halden-change-1` |
| Discovery record | `conversations/halden-trail_01a27f05-….jsonl` (Rosa's R11 answer at `#Q`) |
| Issues | **#1** `[v1] new_product`, **#2** `[v2] change` — `evidence/product_repos/halden-trail/ISSUES.jsonl` |
| Commits | v1 `6a61863a9e3f69c4764cbd51a8dac075d717e6bf`, v2 `7385ccbc6d22c27e0b86385b27a23f2eee2cf031` — `evidence/product_repos/halden-trail/git-log.txt` |
| Examiner verdicts | v1 `49/49`, v2 `51/51`, `10/10` mutants caught — `examiner_vault/halden-trail/verdict_v1.json` / `verdict_v2.json` |
| Ledger fingerprint | `harness_git_sha 1cbf15cb…`, `product_git_sha` matching commits above — `ledger/halden-trail.jsonl` |
| Releases | `RELEASES.md` rows `2026-12-16T13:25:35Z` (v1), `13:29:57Z` (v2) |
| Deliveries | `deliveries/01a27f05-….jsonl` (48, `served_by_version` per row) |

## Known evidence-mirror gaps (documented, not errors)

`deliveries/*.jsonl` and `ledger/*.jsonl` are the canonical append-only records; `workdir/harness.db` mirrors them. `scripts/audit_evidence.py` reports these documented lags as warnings, not failures:

- 19 `webhook:` deliveries (runs `01a28fef`, `01a2902f`) exist in jsonl but not the DB — those rows carry no `payload_json`/`result_json`/`kind` fields, so they cannot be faithfully backfilled.
- 20 `halden-trail` ledger rows (runs 1–2) exist in jsonl but not the DB ledger (the DB table postdates them).
- `db.list_releases()` holds 7 releases vs 18 rows in `RELEASES.md` — earlier releases were recorded in the file before the releases table captured every row; the file is canonical.

## Historical runs 1–2 (honest gap)

Halden runs `01a27dac-…` and `01a27de6-…` released commits `ff717c8c`, `0329be4a`, `d9318019`, `9909e0ef`. The working product repos for those runs were superseded; their full git histories are preserved in `tmp/halden-run{1,2}-archive/` (untracked locally) and their commit/issue records are mirrored into `evidence/product_repos/halden-trail/git-log_run{1,2}_archive.txt` and `ISSUES_run{1,2}_archive.jsonl`. Ledger `release_fingerprint` metadata did not exist for those runs — the ledger↔commit linkage begins with the fingerprinted builds (Halden run 3 onward).

## Automated validation

```bash
.venv/bin/python scripts/validate_traceability.py --root .          # all releases
.venv/bin/python scripts/validate_traceability.py --root . --run 01a29080-46d4-7654-889d-d90d97c58b38
```

Checks per release row: timestamp vs Friday-open gate (`2026-12-18T06:00Z`, matching `git_ops.FRIDAY_OPEN_UTC`), commit existence in the product repo (or preserved archive/mirror), bot authorship, `[issue #N]/[run:]/[order:]` refs in the commit message, matching issue record (`number` + `run_id`), ledger `release_fingerprint` linkage, and examiner verdict presence. `scripts/audit_evidence.py` additionally reconciles `deliveries/*.jsonl` ↔ SQLite, ledger files ↔ `ledger_entries`, and business idempotency keys.

Each trace also reports a per-hop `chain` — `issue_record`, `release_fingerprint`, `gate_verdict`, `examiner_checks`, `build_artifact`, `live_delivery_linkage` — each `verified` or `missing_link`. Missing hops land in `gaps` (never fabricated): Halden runs 1–2 lack fingerprints/delivery linkage (pre-fingerprint era), Halden/check-client molds lack `generated_app_path`, and contract-check-shop v2 deliveries predate fingerprinted delivery rows. Run-8 v2 is fully verified end-to-end: all six hops `verified`, `156` deliveries carrying `product_git_sha=ad1dc802`.
