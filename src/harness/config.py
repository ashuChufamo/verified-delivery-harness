"""Configuration for the Verified Delivery Harness."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class HarnessConfig:
    repo_root: Path
    host: str
    port: int
    registration_secret: str
    signature_max_age_seconds: int
    allow_unsigned_local: bool
    harness_name: str
    harness_version: str
    harness_repo_url: str
    workdir: Path
    examiner_dir: Path
    db_path: Path
    ledger_dir: Path
    conversations_dir: Path
    deliveries_dir: Path
    git_remote: str
    model_openai_base_url: str
    model_anthropic_base_url: str
    model_api_key: str
    budget_usd: float
    github_token: str
    github_owner: str
    git_author_name: str
    git_author_email: str
    default_deliver_timeout_seconds: float
    public_url: str = ""
    relay_key: str = ""
    relay_url: str = "https://simhours.10academy.org/api/mcp/relay"

    @classmethod
    def from_env(cls, repo_root: Path | None = None) -> "HarnessConfig":
        root = (repo_root or Path(__file__).resolve().parents[2]).resolve()
        env_file = root / ".env"
        if env_file.exists():
            load_dotenv(env_file, override=False)

        workdir = Path(os.getenv("SIMHOURS_WORKDIR", str(root / "workdir"))).resolve()
        examiner_dir = Path(
            os.getenv("SIMHOURS_EXAMINER_DIR", str(root / "examiner_vault"))
        ).resolve()
        db_path = Path(
            os.getenv("HARNESS_DB_PATH", str(workdir / "harness.db"))
        ).resolve()

        return cls(
            repo_root=root,
            host=os.getenv("HOST", "0.0.0.0"),
            port=int(os.getenv("PORT", "8000")),
            registration_secret=os.getenv("SIMHOURS_REGISTRATION_SECRET", ""),
            signature_max_age_seconds=int(
                os.getenv("SIMHOURS_SIGNATURE_MAX_AGE_SECONDS", "300")
            ),
            allow_unsigned_local=_env_bool("HARNESS_ALLOW_UNSIGNED_LOCAL", False),
            harness_name=os.getenv("HARNESS_NAME", "verified-delivery-harness"),
            harness_version=os.getenv("HARNESS_VERSION", "0.1.0"),
            harness_repo_url=os.getenv(
                "HARNESS_REPO_URL",
                "https://github.com/ashuChufamo/verified-delivery-harness",
            ),
            workdir=workdir,
            examiner_dir=examiner_dir,
            db_path=db_path,
            ledger_dir=Path(os.getenv("HARNESS_LEDGER_DIR", str(root / "ledger"))).resolve(),
            conversations_dir=Path(
                os.getenv("HARNESS_CONVERSATIONS_DIR", str(root / "conversations"))
            ).resolve(),
            deliveries_dir=Path(
                os.getenv("HARNESS_DELIVERIES_DIR", str(root / "deliveries"))
            ).resolve(),
            git_remote=os.getenv("SIMHOURS_GIT_REMOTE", "").strip(),
            model_openai_base_url=os.getenv("SIMHOURS_MODEL_OPENAI_BASE_URL", "").strip(),
            model_anthropic_base_url=os.getenv("SIMHOURS_MODEL_ANTHROPIC_BASE_URL", "").strip(),
            model_api_key=os.getenv("SIMHOURS_MODEL_API_KEY", "").strip(),
            budget_usd=float(os.getenv("SIMHOURS_BUDGET_USD", "5.0")),
            github_token=os.getenv("HARNESS_GITHUB_TOKEN", "").strip(),
            github_owner=os.getenv("HARNESS_GITHUB_OWNER", "").strip(),
            git_author_name=os.getenv("HARNESS_GIT_AUTHOR_NAME", "verified-delivery-bot"),
            git_author_email=os.getenv(
                "HARNESS_GIT_AUTHOR_EMAIL", "bot@verified-delivery.local"
            ),
            default_deliver_timeout_seconds=float(
                os.getenv("HARNESS_DELIVER_TIMEOUT_SECONDS", "55.0")
            ),
            public_url=os.getenv("HARNESS_PUBLIC_URL", "").strip().rstrip("/"),
            relay_key=os.getenv("SIMHOURS_RELAY_KEY", "").strip(),
            relay_url=os.getenv(
                "SIMHOURS_RELAY_URL", "https://simhours.10academy.org/api/mcp/relay"
            ).strip(),
        )

    def ensure_dirs(self) -> None:
        for d in (
            self.workdir,
            self.workdir / "products",
            self.examiner_dir,
            self.db_path.parent,
            self.ledger_dir,
            self.conversations_dir,
            self.deliveries_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)
