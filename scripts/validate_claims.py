#!/usr/bin/env python3
"""Claims validator: every evidence reference in a claims doc must resolve.

- Backtick-quoted file paths (or paths inside evidence columns) must exist,
  with `…`/`...` treated as a glob wildcard.
- Trust-matrix rows must carry a recognized verification status and a
  non-empty basis/evidence cell.

Usage: validate_claims.py --root . --file CLAIMS.md [--file FINAL_INTERVIEW_EVIDENCE.md]
"""
from __future__ import annotations

import argparse
import glob
import re
import sys
from pathlib import Path

STATUS_TOKENS = (
    "Safe to rely on now",
    "Appropriate with human supervision",
    "Requires another run or fix",
    "Requires care",
    "Requires improvement",
    "Not verified",
    "verified",
    "partially verified",
    "unverified",
)

_PATH_RE = re.compile(
    r"`([A-Za-z0-9_./-]+(?:\.py|\.md|\.json|\.jsonl|\.txt|\.toml|\.yaml|\.yml|…|…jsonl)[A-Za-z0-9_./-]*)`"
)
# bare paths written without backticks in evidence columns
_BARE_RE = re.compile(r"(?<![\w/])((?:src|tests|scripts|ledger|conversations|deliveries|evidence|examiner_vault|workdir|tmp)/[A-Za-z0-9_./-]+)")

SKIP = {"py", "json", "jsonl", "md", "txt"}


def _paths_in(text: str) -> list[str]:
    found = set(_PATH_RE.findall(text))
    for line in text.splitlines():
        if line.strip().startswith("|"):
            found.update(_BARE_RE.findall(line))
    return sorted(p for p in found if p not in SKIP)


def _exists(root: Path, ref: str) -> bool:
    ref = ref.strip().rstrip(".,;:)")
    if not ref:
        return True
    if "…" in ref or "*" in ref:
        pat = str(root / ref.replace("…", "*"))
        return bool(glob.glob(pat))
    if (root / ref).exists() or (root / ref.rsplit("#", 1)[0]).exists():
        return True
    if "/" not in ref:
        # bare filename: must exist somewhere in the repo's code/evidence dirs
        for base in ("src", "scripts", "tests", "workdir", "evidence", ""):
            if glob.glob(str(root / base / "**" / ref), recursive=True):
                return True
        return False
    return False


def validate_file(root: Path, rel: str) -> dict:
    path = root / rel
    errors: list[str] = []
    if not path.exists():
        return {"file": rel, "errors": [f"{rel} missing"], "paths_checked": 0}
    text = path.read_text(encoding="utf-8")
    checked = 0
    for ref in _paths_in(text):
        checked += 1
        if not _exists(root, ref):
            errors.append(f"{rel}: referenced path does not exist: {ref}")
    # trust-matrix rows: a `| cap | status | basis |` row must contain a
    # recognized status and a non-empty basis cell
    in_matrix = False
    for line in text.splitlines():
        if re.search(r"capability\s*\|\s*status|Claim\s*\|\s*Verification", line, re.I):
            in_matrix = True
            continue
        if in_matrix:
            if not line.strip():
                continue
            if not line.strip().startswith("|"):
                in_matrix = False
                continue
            if set(line.strip()) <= set("|-: "):
                continue  # separator row
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) >= 3:
                status_cell = cells[1].lower()
                basis = cells[2]
                if not any(s.lower() in status_cell for s in STATUS_TOKENS):
                    errors.append(f"{rel}: matrix row lacks recognized status: {cells[0][:50]}")
                if not basis or basis in {"—", "-", "n/a", "N/A"}:
                    errors.append(f"{rel}: matrix row lacks evidence basis: {cells[0][:50]}")
    return {"file": rel, "errors": errors, "paths_checked": checked}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True, type=Path)
    ap.add_argument("--file", action="append", default=None)
    args = ap.parse_args()
    files = args.file or ["CLAIMS.md", "FINAL_INTERVIEW_EVIDENCE.md"]
    all_errors: list[str] = []
    total = 0
    for rel in files:
        res = validate_file(args.root.resolve(), rel)
        total += res["paths_checked"]
        all_errors.extend(res["errors"])
    print(f"checked {total} path references across {files}")
    for e in all_errors:
        print(" ERROR:", e)
    print("verdict:", "ok" if not all_errors else "fail")
    return 1 if all_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
