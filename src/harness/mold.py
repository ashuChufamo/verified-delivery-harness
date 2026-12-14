"""Versioned machine-readable and human-readable product Mold schema."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal


@dataclass(frozen=True)
class MoldRule:
    rule_id: str
    description: str
    source_stakeholder: str
    source_conversation_ref: str
    preconditions: list[str]
    decision_logic: str
    exceptions: list[str]
    required_side_effects: list[str]
    reason: str
    status: Literal["confirmed", "default"]
    applicable_policy_version: str
    check_id: str


@dataclass
class Mold:
    product_id: str
    client_name: str
    version: str
    virtual_now: str
    request_text: str
    success_criteria: list[str]
    services: list[str]
    stakeholders: list[dict[str, Any]]
    rules: list[MoldRule] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    conflicts_resolved: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "product_id": self.product_id,
            "client_name": self.client_name,
            "version": self.version,
            "virtual_now": self.virtual_now,
            "request_text": self.request_text,
            "success_criteria": self.success_criteria,
            "services": self.services,
            "stakeholders": self.stakeholders,
            "rules": [asdict(r) for r in self.rules],
            "decisions": self.decisions,
            "conflicts_resolved": self.conflicts_resolved,
        }

    def to_markdown(self) -> str:
        lines = [
            f"# Product Mold: {self.client_name} (`{self.product_id}` @ `{self.version}`)",
            "",
            f"- **Virtual Now**: `{self.virtual_now}`",
            f"- **Request**: {self.request_text}",
            f"- **Services**: {', '.join(self.services) or 'N/A'}",
            "",
            "## Success Criteria",
        ]
        for sc in self.success_criteria:
            lines.append(f"- {sc}")

        lines.extend(["", "## Conflicts Resolved"])
        if not self.conflicts_resolved:
            lines.append("- None")
        else:
            for c in self.conflicts_resolved:
                lines.append(
                    f"- **{c.get('conflict_id')}**: {c.get('summary')} -> "
                    f"Resolution: {c.get('resolution')} (`{c.get('source_ref')}`)"
                )

        lines.extend(["", "## Rules"])
        for r in self.rules:
            lines.extend(
                [
                    f"### {r.rule_id} [{r.status.upper()}] (`{r.applicable_policy_version}`, check `{r.check_id}`)",
                    f"- **Description**: {r.description}",
                    f"- **Source**: `{r.source_stakeholder}` ({r.source_conversation_ref})",
                    f"- **Preconditions**: {'; '.join(r.preconditions) or 'None'}",
                    f"- **Decision Logic**: {r.decision_logic}",
                    f"- **Exceptions**: {'; '.join(r.exceptions) or 'None'}",
                    f"- **Side Effects**: {', '.join(r.required_side_effects) or 'None'}",
                    f"- **Reason**: {r.reason}",
                    "",
                ]
            )
        return "\n".join(lines)

    def write_to_repo(self, repo_dir: Path) -> tuple[Path, Path]:
        json_path = repo_dir / "mold.json"
        md_path = repo_dir / "MOLD.md"
        json_path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        md_path.write_text(self.to_markdown(), encoding="utf-8")
        return json_path, md_path
