"""Domain-independent versioned Mold schema, validator, and markdown renderer."""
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
    status: Literal["confirmed", "inferred", "default"]
    applicable_policy_version: str
    check_id: str
    # Declarative structured fields enabling domain-independent execution & code synthesis
    priority: int = 100
    when: dict[str, Any] = field(default_factory=dict)
    action: dict[str, Any] = field(default_factory=dict)


@dataclass
class Mold:
    product_id: str
    client_name: str
    domain: str
    version: str
    virtual_now: str
    request_text: str
    business_objectives: list[str]
    entities_and_relationships: list[dict[str, Any]]
    decision_precedence: list[str]
    service_interfaces: list[dict[str, Any]]
    permissions_and_approvals: dict[str, Any]
    state_transitions: list[dict[str, Any]]
    financial_constraints: dict[str, Any]
    scheduled_events: list[dict[str, Any]]
    failure_handling: dict[str, Any]
    acceptance_criteria: list[str]
    stakeholders: list[dict[str, Any]]
    rules: list[MoldRule] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    conflicts_resolved: list[dict[str, Any]] = field(default_factory=list)
    explicit_defaults: list[dict[str, Any]] = field(default_factory=list)
    evidence_references: list[str] = field(default_factory=list)
    # Learned runtime parameters (drive generated app behavior directly)
    learned_params: dict[str, Any] = field(default_factory=dict)
    # Backward-compatible aliases
    success_criteria: list[str] = field(default_factory=list)
    services: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "product_id": self.product_id,
            "client_name": self.client_name,
            "domain": self.domain,
            "version": self.version,
            "virtual_now": self.virtual_now,
            "request_text": self.request_text,
            "business_objectives": self.business_objectives,
            "entities_and_relationships": self.entities_and_relationships,
            "decision_precedence": self.decision_precedence,
            "service_interfaces": self.service_interfaces,
            "permissions_and_approvals": self.permissions_and_approvals,
            "state_transitions": self.state_transitions,
            "financial_constraints": self.financial_constraints,
            "scheduled_events": self.scheduled_events,
            "failure_handling": self.failure_handling,
            "acceptance_criteria": self.acceptance_criteria,
            "stakeholders": self.stakeholders,
            "rules": [asdict(r) for r in self.rules],
            "decisions": self.decisions,
            "conflicts_resolved": self.conflicts_resolved,
            "explicit_defaults": self.explicit_defaults,
            "evidence_references": self.evidence_references,
            "learned_params": self.learned_params,
            "success_criteria": self.success_criteria or self.acceptance_criteria,
            "services": self.services or [s.get("name", "") for s in self.service_interfaces if s.get("name")],
        }

    def to_markdown(self) -> str:
        lines = [
            f"# Product Mold: {self.client_name} (`{self.product_id}` @ `{self.version}`)",
            "",
            f"- **Domain**: `{self.domain}`",
            f"- **Virtual Now**: `{self.virtual_now}`",
            f"- **Request**: {self.request_text}",
            f"- **Services**: {', '.join(self.services) or 'N/A'}",
            "",
            "## Business Objectives & Acceptance Criteria",
        ]
        for obj in self.business_objectives:
            lines.append(f"- Objective: {obj}")
        for ac in self.acceptance_criteria:
            lines.append(f"- Acceptance: {ac}")

        lines.extend(["", "## Decision Precedence"])
        for idx, item in enumerate(self.decision_precedence, 1):
            lines.append(f"{idx}. {item}")

        lines.extend(["", "## Explicit Defaults"])
        if not self.explicit_defaults:
            lines.append("- None (all parameters confirmed by stakeholders)")
        else:
            for d in self.explicit_defaults:
                extra = ""
                if d.get("provenance") or d.get("risk"):
                    extra = (
                        f" [status: {d.get('status', 'default')};"
                        f" provenance: {d.get('provenance', 'n/a')};"
                        f" risk: {d.get('risk', 'n/a')}]"
                    )
                lines.append(f"- **{d.get('field')}** = `{d.get('value')}`: {d.get('reason')}{extra}")

        lines.extend(["", "## Conflicts Resolved"])
        if not self.conflicts_resolved:
            lines.append("- None")
        else:
            for c in self.conflicts_resolved:
                if c.get("field"):
                    lines.append(
                        f"- **{c.get('field')}**: model value `{c.get('model_value')}` -> "
                        f"resolved to `{c.get('resolved_to')}` ({c.get('basis')})"
                    )
                else:
                    lines.append(
                        f"- **{c.get('conflict_id')}**: {c.get('summary')} -> "
                        f"Resolution: {c.get('resolution')} (`{c.get('source_ref')}`)"
                    )

        lines.extend(["", "## Business Rules"])
        for r in self.rules:
            lines.extend(
                [
                    f"### {r.rule_id} [{r.status.upper()}] (`{r.applicable_policy_version}`, check `{r.check_id}`, priority `{r.priority}`)",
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


class MoldValidationError(ValueError):
    """Raised when a compiled Mold fails pre-implementation validation."""


def validate_mold(mold: Mold) -> list[str]:
    """Validate structural completeness, provenance, defaults, and checks before implementation."""
    errors: list[str] = []
    if not mold.product_id:
        errors.append("Missing product_id")
    if not mold.business_objectives:
        errors.append("Missing business_objectives")
    if not mold.entities_and_relationships:
        errors.append("Missing entities_and_relationships")
    if not mold.decision_precedence:
        errors.append("Missing decision_precedence")
    if not mold.service_interfaces:
        errors.append("Missing service_interfaces")
    if not mold.permissions_and_approvals:
        errors.append("Missing permissions_and_approvals")
    if not mold.state_transitions:
        errors.append("Missing state_transitions")
    if not mold.financial_constraints:
        errors.append("Missing financial_constraints")
    if not mold.failure_handling:
        errors.append("Missing failure_handling")
    if not mold.acceptance_criteria:
        errors.append("Missing acceptance_criteria")
    if not mold.rules:
        errors.append("Mold must define at least one business rule")

    seen_ids: set[str] = set()
    for r in mold.rules:
        if r.rule_id in seen_ids:
            errors.append(f"Duplicate rule_id: {r.rule_id}")
        seen_ids.add(r.rule_id)
        if not r.reason.strip():
            errors.append(f"Rule {r.rule_id} missing reason")
        if r.status not in {"confirmed", "inferred", "default"}:
            errors.append(f"Rule {r.rule_id} invalid status: {r.status}")
        if not r.check_id.strip():
            errors.append(f"Rule {r.rule_id} missing check_id")
        if not r.source_conversation_ref.strip():
            errors.append(f"Rule {r.rule_id} missing source_conversation_ref")

    if errors:
        raise MoldValidationError("; ".join(errors))
    return []
