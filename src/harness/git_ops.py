"""Harness-owned Git repository, issue, and commit management.

Supports:
1. Sandbox mode (`SIMHOURS_GIT_REMOTE`): initializes/pushes product repos to the provided remote.
2. GitHub bot mode (`HARNESS_GITHUB_TOKEN` + `HARNESS_GITHUB_OWNER`): creates repos and issues
   via GitHub REST API under the harness's own bot identity.
3. Local bare-remote fallback (`workdir/remotes/<product_id>.git`) for offline tests & verification.
"""
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from harness.config import HarnessConfig

FRIDAY_OPEN_UTC = datetime(2026, 12, 18, 6, 0, 0, tzinfo=timezone.utc)


class GitOpsError(RuntimeError):
    """Raised when git/GitHub repository automation fails or violates policy gates."""


@dataclass(frozen=True)
class CommitRecord:
    product_id: str
    repo_path: Path
    repo_url: str
    commit_sha: str
    issue_number: int | None
    issue_url: str | None


class HarnessGitManager:
    """Creates and updates product repositories under the harness's own identity."""

    def __init__(self, config: HarnessConfig) -> None:
        self.config = config

    def _run_git(self, cwd: Path, args: list[str], extra_env: dict[str, str] | None = None) -> str:
        env = os.environ.copy()
        env.update(
            {
                "GIT_AUTHOR_NAME": self.config.git_author_name,
                "GIT_AUTHOR_EMAIL": self.config.git_author_email,
                "GIT_COMMITTER_NAME": self.config.git_author_name,
                "GIT_COMMITTER_EMAIL": self.config.git_author_email,
            }
        )
        if extra_env:
            env.update(extra_env)
        proc = subprocess.run(
            ["git", "-c", "safe.directory=*", *args],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise GitOpsError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")
        return proc.stdout.strip()

    def check_friday_timestamp_gate(
        self,
        client_name: str,
        is_friday_scenario: bool = False,
        now_utc: datetime | None = None,
    ) -> None:
        """Prevent accidental Friday-product commits prior to Friday 2026-12-18 06:00 UTC."""
        if not is_friday_scenario:
            return
        now = now_utc or datetime.now(timezone.utc)
        if now < FRIDAY_OPEN_UTC:
            raise GitOpsError(
                f"Blocked Friday product commit for '{client_name}' before {FRIDAY_OPEN_UTC.isoformat()} "
                f"(current UTC: {now.isoformat()})"
            )

    def _resolve_remote_url(self, product_id: str, repo_name: str) -> str:
        if self.config.git_remote:
            base = self.config.git_remote.rstrip("/")
            if base.endswith(".git") or "/" in base.split("://")[-1]:
                return base
            return f"{base}/{repo_name}.git"

        if self.config.github_token and self.config.github_owner:
            return f"https://github.com/{self.config.github_owner}/{repo_name}.git"

        bare = self.config.workdir / "remotes" / f"{product_id}.git"
        if not bare.exists():
            bare.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
        return str(bare)

    def _ensure_github_repo(self, repo_name: str, description: str) -> str | None:
        if not (self.config.github_token and self.config.github_owner):
            return None
        headers = {
            "Authorization": f"Bearer {self.config.github_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        with httpx.Client(timeout=20.0) as client:
            check = client.get(
                f"https://api.github.com/repos/{self.config.github_owner}/{repo_name}",
                headers=headers,
            )
            if check.status_code == 200:
                return check.json()["html_url"]

            # Create under authenticated user or org
            me = client.get("https://api.github.com/user", headers=headers)
            if me.status_code == 200 and me.json().get("login") == self.config.github_owner:
                endpoint = "https://api.github.com/user/repos"
            else:
                endpoint = f"https://api.github.com/orgs/{self.config.github_owner}/repos"
            resp = client.post(
                endpoint,
                headers=headers,
                json={"name": repo_name, "description": description, "private": False, "auto_init": False},
            )
            if resp.status_code not in (200, 201, 422):
                raise GitOpsError(f"GitHub repo creation failed ({resp.status_code}): {resp.text}")
            if resp.status_code in (200, 201):
                return resp.json()["html_url"]
        return f"https://github.com/{self.config.github_owner}/{repo_name}"

    def _create_issue(
        self, repo_dir: Path, repo_name: str, title: str, body: str, run_id: str
    ) -> tuple[int, str | None]:
        """Create an issue on GitHub (if configured) or deterministic local issue log."""
        if self.config.github_token and self.config.github_owner and not self.config.git_remote:
            headers = {
                "Authorization": f"Bearer {self.config.github_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }
            with httpx.Client(timeout=20.0) as client:
                resp = client.post(
                    f"https://api.github.com/repos/{self.config.github_owner}/{repo_name}/issues",
                    headers=headers,
                    json={"title": title, "body": body},
                )
                if resp.status_code in (200, 201):
                    data = resp.json()
                    return int(data["number"]), data.get("html_url")

        issues_file = repo_dir / "ISSUES.jsonl"
        existing = issues_file.read_text(encoding="utf-8").splitlines() if issues_file.exists() else []
        issue_num = len(existing) + 1
        record = {
            "number": issue_num,
            "title": title,
            "body": body,
            "run_id": run_id,
            "created_by": self.config.git_author_name,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        with issues_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
        return issue_num, None

    def ensure_product_repo(self, product_id: str, client_name: str) -> tuple[Path, str]:
        safe_id = "".join(c if c.isalnum() or c in "-_" else "-" for c in product_id.lower()).strip("-")
        repo_name = f"product-{safe_id}"
        repo_dir = self.config.workdir / "products" / safe_id
        repo_dir.mkdir(parents=True, exist_ok=True)

        remote_url = self._resolve_remote_url(safe_id, repo_name)
        gh_html = self._ensure_github_repo(repo_name, f"Harness-built product for {client_name}")

        if not (repo_dir / ".git").exists():
            self._run_git(repo_dir, ["init", "-b", "main"])
            self._run_git(repo_dir, ["config", "user.name", self.config.git_author_name])
            self._run_git(repo_dir, ["config", "user.email", self.config.git_author_email])
            self._run_git(repo_dir, ["remote", "add", "origin", remote_url])
        else:
            existing_remote = self._run_git(repo_dir, ["remote", "get-url", "origin"])
            if existing_remote != remote_url:
                self._run_git(repo_dir, ["remote", "set-url", "origin", remote_url])

        return repo_dir, (gh_html or remote_url)

    def commit_and_push_release(
        self,
        *,
        product_id: str,
        client_name: str,
        run_id: str,
        order_id: str,
        version: str,
        issue_title: str,
        issue_body: str,
        commit_summary: str,
        is_friday_scenario: bool = False,
    ) -> CommitRecord:
        self.check_friday_timestamp_gate(client_name, is_friday_scenario=is_friday_scenario)
        repo_dir, public_repo_url = self.ensure_product_repo(product_id, client_name)
        safe_id = repo_dir.name
        repo_name = f"product-{safe_id}"

        issue_num, issue_url = self._create_issue(repo_dir, repo_name, issue_title, issue_body, run_id)
        self._run_git(repo_dir, ["add", "-A"])

        # Allow commit even if metadata only changed; fail only if truly empty tree
        status = self._run_git(repo_dir, ["status", "--porcelain"])
        commit_msg = f"{commit_summary} (version {version}) [issue #{issue_num}] [run:{run_id}] [order:{order_id}]"
        if status:
            self._run_git(repo_dir, ["commit", "-m", commit_msg])
        else:
            self._run_git(repo_dir, ["commit", "--allow-empty", "-m", commit_msg])

        commit_sha = self._run_git(repo_dir, ["rev-parse", "HEAD"])

        # Push using authenticated URL if GitHub token is present and no sandbox remote overrides it
        push_remote = "origin"
        if self.config.github_token and self.config.github_owner and not self.config.git_remote:
            push_remote = (
                f"https://x-access-token:{self.config.github_token}"
                f"@github.com/{self.config.github_owner}/{repo_name}.git"
            )

        try:
            self._run_git(repo_dir, ["push", "-u", push_remote, "HEAD:main"])
        except GitOpsError:
            # In offline unit tests without remote credentials, keep local commit if remote is unreachable
            if self.config.git_remote:
                raise

        return CommitRecord(
            product_id=product_id,
            repo_path=repo_dir,
            repo_url=public_repo_url,
            commit_sha=commit_sha,
            issue_number=issue_num,
            issue_url=issue_url,
        )
