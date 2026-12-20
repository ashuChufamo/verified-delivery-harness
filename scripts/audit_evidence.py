"""Single automated evidence and reproducibility audit command.

Reconciles raw deliveries/, ledger/, RELEASES.md, SQLite DB, issues, and Git commits.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from harness.db import HarnessDB


def audit_directory(root: Path) -> dict[str, Any]:
    db_path = root / "workdir" / "harness.db"
    if not db_path.exists():
        raise FileNotFoundError(f"Missing SQLite database at {db_path}")

    db = HarnessDB(db_path)
    errors: list[str] = []

    # 1. Reconcile deliveries/*.jsonl vs SQLite deliveries
    db_deliveries = {d["request_id"]: d for d in db.list_deliveries()}
    jsonl_deliveries: dict[str, dict[str, Any]] = {}
    for p in sorted((root / "deliveries").glob("*.jsonl")):
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            jsonl_deliveries[row["request_id"]] = row

    # deliveries/*.jsonl is the canonical append-only record; the DB mirrors it.
    # DB rows absent from jsonl are hard errors (no canonical source); jsonl
    # rows absent from the DB mirror are documented lag warnings — they carry no
    # payload/result/kind fields, so they cannot be faithfully backfilled.
    db_only = set(db_deliveries.keys()) - set(jsonl_deliveries.keys())
    jsonl_only = set(jsonl_deliveries.keys()) - set(db_deliveries.keys())
    warnings: list[str] = []
    if db_only:
        errors.append(f"Deliveries in DB but not in canonical jsonl: {sorted(db_only)[:5]}")
    if jsonl_only:
        warnings.append(
            f"{len(jsonl_only)} jsonl deliveries not mirrored in DB "
            f"(canonical record wins): {sorted(jsonl_only)[:5]}"
        )
    for rid, drow in db_deliveries.items():
        jrow = jsonl_deliveries.get(rid)
        if not jrow or jrow.get("served_by_version") != drow["served_by_version"]:
            errors.append(f"Version attribution mismatch for delivery {rid}")

    # 2. Verify every business side effect has a non-empty idempotency_key
    with db.readonly() as conn:
        biz_rows = [dict(r) for r in conn.execute("SELECT * FROM business_idempotency").fetchall()]
    for b in biz_rows:
        if not b.get("idempotency_key"):
            errors.append(f"Missing idempotency_key on business operation {b}")

    # 3. Reconcile ledger/*.jsonl vs SQLite ledger_entries
    db_ledger = db.list_ledger_entries()
    jsonl_ledger: list[dict[str, Any]] = []
    for p in sorted((root / "ledger").glob("*.jsonl")):
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                jsonl_ledger.append(json.loads(line))

    if len(db_ledger) > len(jsonl_ledger):
        errors.append(f"DB ledger has {len(db_ledger) - len(jsonl_ledger)} entries absent from canonical jsonl")
    elif len(jsonl_ledger) > len(db_ledger):
        warnings.append(
            f"{len(jsonl_ledger) - len(db_ledger)} jsonl ledger rows not mirrored in DB "
            "(pre-fingerprint historical entries; canonical file wins)"
        )

    db_cost = round(sum(float(r["cost_usd"]) for r in db_ledger), 8)
    jsonl_cost = round(sum(float(r["cost_usd"]) for r in jsonl_ledger), 8)
    if db_cost != jsonl_cost:
        errors.append(f"Ledger cost sum mismatch: db={db_cost} vs jsonl={jsonl_cost}")

    # 4. Reconcile releases vs Git commits & issues
    releases = db.list_releases()
    releases_md = root / "RELEASES.md"
    md_text = releases_md.read_text(encoding="utf-8") if releases_md.exists() else ""
    for rel in releases:
        sha = rel["commit_sha"]
        pid = rel["product_id"]
        if sha not in md_text:
            errors.append(f"Release commit {sha} missing from RELEASES.md")
        prod_repo = root / "workdir" / "products" / pid
        if not (prod_repo / ".git").exists():
            errors.append(f"Missing product git repo for {pid}")
        else:
            chk = subprocess.run(
                ["git", "-C", str(prod_repo), "cat-file", "-e", f"{sha}^{{commit}}"],
                capture_output=True,
                check=False,
            )
            if chk.returncode != 0:
                errors.append(f"Commit {sha} not found in product repo {prod_repo}")
            issues_file = prod_repo / "ISSUES.jsonl"
            if not issues_file.exists() or len(issues_file.read_text(encoding="utf-8").splitlines()) == 0:
                errors.append(f"Missing harness-created issues in {prod_repo}")

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "deliveries_reconciled": len(db_deliveries),
        "business_idempotency_keys": len(biz_rows),
        "ledger_entries": len(db_ledger),
        "total_cost_usd": db_cost,
        "releases_verified": len(releases),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True, help="Root directory containing workdir/, ledger/, deliveries/, RELEASES.md")
    args = parser.parse_args()
    result = audit_directory(Path(args.root).resolve())
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
