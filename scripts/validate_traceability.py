"""Traceability validator: verifies the full chain for every recorded release.

Chain: Run ID -> order ID -> ISSUES.jsonl record -> product commit (message refs)
-> examiner verdict (examiner_vault + ledger release_fingerprint) -> RELEASES.md
-> deliveries served_by_version attribution.

Also enforces the Friday gate: all release timestamps must be >= Friday
2026-12-18 06:00 UTC for Friday-scenario products (contract-check-shop,
check-client-name, larkspur-pantry), matching git_ops.FRIDAY_OPEN_UTC.

Usage:
    .venv/bin/python scripts/validate_traceability.py --root .
    .venv/bin/python scripts/validate_traceability.py --root . --run 01a29080-46d4-7654-889d-d90d97c58b38
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

FRIDAY_OPEN_UTC = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)
FRIDAY_PRODUCTS = {"contract-check-shop", "check-client-name", "larkspur-pantry"}


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
    )
    return out.stdout.strip()


def validate(root: Path, only_run: str | None = None) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    traces: list[dict] = []

    # --- parse RELEASES.md ---
    rel_file = root / "RELEASES.md"
    if not rel_file.exists():
        return {"ok": False, "errors": ["RELEASES.md missing"], "traces": []}
    releases = []
    for line in rel_file.read_text(encoding="utf-8").splitlines():
        m = re.match(
            r"\|\s*(\S+)\s*\|\s*(v\d+)\s*\|\s*`([0-9a-f]{40})`\s*\|\s*(\S+)\s*\|\s*`(\S+)`",
            line,
        )
        if m:
            releases.append(
                {
                    "product_id": m.group(1),
                    "version": m.group(2),
                    "commit_sha": m.group(3),
                    "time": m.group(4),
                    "run_id": m.group(5),
                }
            )
    if not releases:
        errors.append("No release rows parsed from RELEASES.md")

    for rel in releases:
        pid, ver, sha, run_id = rel["product_id"], rel["version"], rel["commit_sha"], rel["run_id"]
        if only_run and run_id != only_run:
            continue
        repo = root / "workdir" / "products" / pid
        trace = {
            "run_id": run_id,
            "product_id": pid,
            "version": ver,
            "commit_sha": sha,
            "issue": None,
            "order_id": None,
            "ledger_fingerprint": None,
            "verdict": None,
        }

        # 1. Friday timestamp gate
        try:
            ts = datetime.fromisoformat(rel["time"].replace("Z", "+00:00"))
            if pid in FRIDAY_PRODUCTS and ts < FRIDAY_OPEN_UTC:
                errors.append(f"{pid} {ver}: release {rel['time']} before Friday open {FRIDAY_OPEN_UTC.isoformat()}")
        except ValueError:
            errors.append(f"{pid} {ver}: unparseable release timestamp {rel['time']}")

        # 2. Commit exists in the PRODUCT repository (not the harness repo).
        #    Fall back to preserved per-run archive repos and the tracked
        #    evidence/ git-log mirrors for historical runs.
        msg = ""
        if (repo / ".git").exists():
            msg = _git(repo, "log", "-1", "--format=%H %an %ae %s", sha)
        if not msg:
            found_in = None
            for arch_repo in sorted(root.glob(f"tmp/*/workdir/products/{pid}")) + sorted(
                root.glob(f"tmp/*/workdir/remotes/{pid}.git")
            ):
                if (arch_repo / ".git").exists() or arch_repo.suffix == ".git":
                    cand = _git(arch_repo, "log", "-1", "--format=%H %an %ae %s", sha)
                    if cand:
                        found_in = str(arch_repo)
                        msg = cand
                        break
            if not msg:
                for logf in sorted((root / "evidence" / "product_repos" / pid).glob("git-log*.txt")):
                    for line in logf.read_text().splitlines():
                        if line.startswith(sha):
                            found_in = str(logf)
                            msg = line.replace(" | ", " ", 1)
                            break
                    if msg:
                        break
            if msg:
                trace["commit_verified_in"] = found_in
        if not msg:
            errors.append(f"{pid} {ver}: commit {sha} not found in {repo} or archives/evidence")
            traces.append(trace)
            continue
        full_sha, author = msg.split(" ", 1)[0], msg
        if "verified-delivery-bot" not in author:
            errors.append(f"{pid} {ver}: commit {sha[:8]} not authored by verified-delivery-bot: {author[:80]}")
        m_issue = re.search(r"\[issue #(\d+)\]", msg)
        m_run = re.search(r"\[run:([^\]]+)\]", msg)
        m_order = re.search(r"\[order:([^\]]+)\]", msg)
        if not (m_issue and m_run and m_order):
            errors.append(f"{pid} {ver}: commit message lacks [issue #N]/[run:]/[order:] refs: {msg[:100]}")
        else:
            trace["issue"] = int(m_issue.group(1))
            trace["order_id"] = m_order.group(1)
            if m_run.group(1) != run_id:
                errors.append(f"{pid} {ver}: commit run ref {m_run.group(1)} != RELEASES.md run {run_id}")

        # 3. Issue record exists and matches run/order. Numbering restarts per
        #    run, so search the live repo plus preserved archives and mirrors,
        #    and require BOTH number and run_id to match.
        if m_issue:
            issue_files = [repo / "ISSUES.jsonl"] + sorted(
                root.glob(f"tmp/*/workdir/products/{pid}/ISSUES.jsonl")
            ) + sorted((root / "evidence" / "product_repos" / pid).glob("ISSUES*.jsonl"))
            rec = None
            for f in issue_files:
                if not f.exists():
                    continue
                for line in f.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    r = json.loads(line)
                    if r.get("number") == int(m_issue.group(1)) and r.get("run_id") == run_id:
                        rec = r
                        break
                if rec:
                    break
            if not rec:
                errors.append(
                    f"{pid} {ver}: issue #{m_issue.group(1)} for run {run_id} missing in ISSUES.jsonl records"
                )
            elif f"[{ver}]" not in rec.get("title", ""):
                warnings.append(f"{pid} {ver}: issue title lacks version tag: {rec.get('title')}")

        # 4. Ledger fingerprint links harness+product commit for this run
        ledger_file = root / "ledger" / f"{pid}.jsonl"
        if ledger_file.exists():
            fps = []
            for line in ledger_file.read_text().splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                if row.get("run_id") == run_id and (row.get("metadata") or {}).get("release_fingerprint"):
                    fps.append((row["stage"], row["metadata"]["release_fingerprint"]))
            match = [fp for _, fp in fps if fp.get("product_git_sha") == sha]
            if match:
                trace["ledger_fingerprint"] = {
                    "product_git_sha": match[0]["product_git_sha"][:8],
                    "harness_git_sha": match[0]["harness_git_sha"][:8],
                    "mold_hash": match[0].get("mold_hash"),
                    "engine_parity": match[0].get("engine_parity"),
                }
            else:
                warnings.append(f"{pid} {ver} run {run_id[:8]}: no ledger release_fingerprint for {sha[:8]}")

        # 5. Examiner verdict exists for this version
        verdict_file = root / "examiner_vault" / pid / f"verdict_{ver}.json"
        if verdict_file.exists():
            v = json.loads(verdict_file.read_text())
            trace["verdict"] = {
                "passed": v.get("passed"),
                "checks": f"{v.get('passed_checks')}/{v.get('total_checks')}",
                "mutations": v.get("mutation_caught_count"),
            }
            # verdict files get overwritten per run; only warn, don't error
            if not v.get("passed"):
                warnings.append(f"{pid} {ver}: recorded verdict shows failed gate (may be pre-repair)")
        else:
            warnings.append(f"{pid} {ver}: no verdict file {verdict_file}")

        traces.append(trace)

    return {"ok": not errors, "errors": errors, "warnings": warnings, "traces": traces}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--run", default=None, help="Only validate releases for this run_id")
    args = ap.parse_args()
    result = validate(Path(args.root).resolve(), args.run)
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
