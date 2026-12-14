"""Stage and model routing policy engine.

Reuses routing and policy-enforcement principles from Week 1 (`routed-harness-week1`):
- Mandatory tier floors (default, sensitive domains like payments/auth/security, failure step-up)
- Separate model/context for independent examiner vs builder
- Budget ceiling awareness & cost-aware deterministic vs LLM separation
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelSpec:
    provider: str
    model_id: str
    tier: int
    input_usd_per_million: float
    output_usd_per_million: float


@dataclass(frozen=True)
class RoutingDecision:
    stage: str
    harness: str
    model: ModelSpec
    reason: str
    is_sensitive: bool
    mandatory_min_tier: int


DEFAULT_MODELS: list[ModelSpec] = [
    ModelSpec("deterministic", "python-rule-engine", tier=0, input_usd_per_million=0.0, output_usd_per_million=0.0),
    ModelSpec("openai-compatible", "gemini-3.1-flash-lite", tier=1, input_usd_per_million=0.25, output_usd_per_million=1.50),
    ModelSpec("openai-compatible", "gemini-3.8-flash", tier=2, input_usd_per_million=0.75, output_usd_per_million=3.75),
    ModelSpec("openai-compatible", "gemini-3.5-flash", tier=3, input_usd_per_million=1.50, output_usd_per_million=9.00),
]

REGISTERED_HARNESSES = [
    "python-verified-harness",
    "deterministic-runtime",
    "z3-invariant-prover",
]


class StageRouter:
    """Deterministic policy-clamped stage router (Week 1 principles adapted for multi-stage factory)."""

    def __init__(self, models: list[ModelSpec] | None = None) -> None:
        self.models = models or list(DEFAULT_MODELS)

    def _pick_by_min_tier(self, min_tier: int, prefer_distinct_from: str | None = None) -> ModelSpec:
        candidates = [m for m in self.models if m.tier >= min_tier]
        if not candidates:
            candidates = [max(self.models, key=lambda m: m.tier)]
        if prefer_distinct_from:
            distinct = [m for m in candidates if m.model_id != prefer_distinct_from]
            if distinct:
                candidates = distinct
        return min(candidates, key=lambda m: (m.tier, m.input_usd_per_million))

    def route_stage(
        self,
        *,
        stage: str,
        is_sensitive: bool = False,
        prior_failures: int = 0,
        builder_model_id: str | None = None,
        budget_remaining_ratio: float = 1.0,
    ) -> RoutingDecision:
        # Purely deterministic stages require zero LLM spend
        if stage in {"deploy", "gate_z3", "idempotency_check"}:
            model = self.models[0]
            return RoutingDecision(
                stage=stage,
                harness="deterministic-runtime" if stage == "deploy" else "z3-invariant-prover",
                model=model,
                reason="Deterministic execution; zero LLM variance or cost needed",
                is_sensitive=is_sensitive,
                mandatory_min_tier=0,
            )

        min_tier = 1
        if is_sensitive:
            min_tier = max(min_tier, 2)
        if prior_failures > 0:
            min_tier = max(min_tier, 2)
        if stage in {"analyse_mold", "examine"}:
            min_tier = max(min_tier, 2)

        # Examiner must use a different model from the builder when multiple tier>=2 models exist
        prefer_distinct = builder_model_id if stage == "examine" else None

        # Budget clamp: if <15% remaining and non-sensitive, avoid tier 3
        if budget_remaining_ratio < 0.15 and not is_sensitive and min_tier < 3:
            candidates = [m for m in self.models if min_tier <= m.tier <= 2]
            if candidates:
                model = min(candidates, key=lambda m: m.tier)
                return RoutingDecision(
                    stage=stage,
                    harness="python-verified-harness",
                    model=model,
                    reason="Low remaining budget clamped non-sensitive stage to <= tier 2",
                    is_sensitive=is_sensitive,
                    mandatory_min_tier=min_tier,
                )

        model = self._pick_by_min_tier(min_tier, prefer_distinct_from=prefer_distinct)
        reason = (
            f"Stage '{stage}' routed to tier {model.tier} ({model.model_id})"
            + (" [distinct from builder]" if prefer_distinct else "")
            + (" [sensitive floor>=2]" if is_sensitive else "")
            + (" [failure step-up]" if prior_failures > 0 else "")
        )
        return RoutingDecision(
            stage=stage,
            harness="python-verified-harness",
            model=model,
            reason=reason,
            is_sensitive=is_sensitive,
            mandatory_min_tier=min_tier,
        )

    def estimate_cost_usd(
        self, model: ModelSpec, prompt_tokens: int, completion_tokens: int
    ) -> float:
        return round(
            (prompt_tokens * model.input_usd_per_million + completion_tokens * model.output_usd_per_million)
            / 1_000_000.0,
            8,
        )
