"""Verify local HEAD matches remote default branch SHA (Week 1 sync guard)."""
from __future__ import annotations

import subprocess
import sys


def git_out(args: list[str]) -> str:
    proc = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def main() -> int:
    local_sha = git_out(["rev-parse", "HEAD"])
    branch = git_out(["rev-parse", "--abbrev-ref", "HEAD"])
    remote_url = git_out(["remote", "get-url", "origin"])
    remote_head = ""
    if remote_url:
        ls_out = git_out(["ls-remote", "origin", "HEAD"])
        if ls_out:
            remote_head = ls_out.split()[0]

    print(f"Branch: {branch or 'N/A'}")
    print(f"Local HEAD: {local_sha or 'N/A'}")
    print(f"Remote origin URL: {remote_url or 'NONE'}")
    print(f"Remote HEAD: {remote_head or 'N/A'}")
    matched = bool(local_sha and remote_head and local_sha == remote_head)
    print(f"In sync: {matched}")
    return 0 if matched else 1


if __name__ == "__main__":
    raise SystemExit(main())
