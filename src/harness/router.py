"""Stage and model routing policy engine with allowlist, stage budgets, and reserved change budget.

Reuses routing and policy-enforcement principles from Week 1 (`routed-harness-week1`):
- Mandatory tier floors (default, sensitive domains, failure step-up)
- Separate model/context for independent examiner vs builder
- Budget ceiling clamping & cost-aware deterministic vs LLM separation
"""
from __future__ import annotations

from dataclasses import dataclass, field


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
    stage_budget_usd: float


DEFAULT_MODELS: list[ModelSpec] = [
    ModelSpec("deterministic", "python-rule-engine", tier=0, input_usd_per_million=0.0, output_usd_per_million=0.0),
    ModelSpec("openai-compatible", "gemini-3.1-flash-lite", tier=1, input_usd_per_million=0.25, output_usd_per_million=1.50),
    ModelSpec("openai-compatible", "gemini-3.8-flash", tier=2, input_usd_per_million=0.75, output_usd_per_million=3.75),
    ModelSpec("openai-compatible", "gemini-3.5-flash", tier=3, input_usd_per_million=1.50, output_usd_per_million=9.00),
]

DEFAULT_ALLOWLIST: frozenset[str] = frozenset(m.model_id for m in DEFAULT_MODELS)

DEFAULT_STAGE_BUDGETS_USD: dict[str, float] = {
    "discover": 0.50,
    "analyse_mold": 0.50,
    "plan": 0.25,
    "implement": 1.25,
    "repair": 0.75,
    "examine": 0.50,
    "deploy": 0.0,
}

REGISTERED_HARNESSES = [
    "python-verified-harness",
    "deterministic-runtime",
    "z3-invariant-prover",
]


class StageRouter:
    """Deterministic policy-clamped stage router with allowlist and reserved change-order budget."""

    def __init__(
        self,
        models: list[ModelSpec] | None = None,
        allowlist: frozenset[str] | None = None,
        stage_budgets_usd: dict[str, float] | None = None,
        reserved_change_budget_ratio: float = 0.25,
    ) -> None:
        self.models = models or list(DEFAULT_MODELS)
        self.allowlist = allowlist or DEFAULT_ALLOWLIST
        self.stage_budgets_usd = stage_budgets_usd or dict(DEFAULT_STAGE_BUDGETS_USD)
        self.reserved_change_budget_ratio = reserved_change_budget_ratio

    def _allowed_models(self) -> list[ModelSpec]:
        allowed = [m for m in self.models if m.model_id in self.allowlist]
        if not allowed:
            raise ValueError("No allowlisted models available in StageRouter")
        return allowed

    def _pick_by_min_tier(
        self,
        min_tier: int,
        prefer_distinct_from: str | None = None,
        excluded_providers: set[str] | None = None,
    ) -> ModelSpec:
        pool = self._allowed_models()
        if excluded_providers:
            filtered = [m for m in pool if m.provider not in excluded_providers or m.tier == 0]
            if filtered:
                pool = filtered
        candidates = [m for m in pool if m.tier >= min_tier]
        if not candidates:
            candidates = [max(pool, key=lambda m: m.tier)]
        if prefer_distinct_from:
            distinct = [m for m in candidates if m.model_id != prefer_distinct_from]
            if distinct:
                candidates = distinct
        return min(candidates, key=lambda m: (m.tier, m.input_usd_per_million))

    def available_budget_for_order(
        self, *, total_budget_usd: float, spent_usd: float, order_kind: str
    ) -> float:
        """Reserve a share of total budget for mid-shift change orders during initial build."""
        reserved = (
            total_budget_usd * self.reserved_change_budget_ratio
            if order_kind == "new_product"
            else 0.0
        )
        return max(0.0, (total_budget_usd - reserved) - spent_usd)

    def route_stage(
        self,
        *,
        stage: str,
        is_sensitive: bool = False,
        prior_failures: int = 0,
        builder_model_id: str | None = None,
        budget_remaining_ratio: float = 1.0,
        order_kind: str = "new_product",
        excluded_providers: set[str] | None = None,
    ) -> RoutingDecision:
        stage_cap = self.stage_budgets_usd.get(stage, 0.50)
        if stage in {"deploy", "gate_z3", "idempotency_check"}:
            model = self.models[0]
            return RoutingDecision(
                stage=stage,
                harness="deterministic-runtime" if stage == "deploy" else "z3-invariant-prover",
                model=model,
                reason="Deterministic execution; zero LLM variance or cost needed",
                is_sensitive=is_sensitive,
                mandatory_min_tier=0,
                stage_budget_usd=0.0,
            )

        min_tier = 1
        if is_sensitive:
            min_tier = max(min_tier, 2)
        if prior_failures > 0:
            min_tier = max(min_tier, 2)
        if stage in {"analyse_mold", "examine", "repair"}:
            min_tier = max(min_tier, 2)

        prefer_distinct = builder_model_id if stage == "examine" else None

        if budget_remaining_ratio < 0.15 and not is_sensitive and min_tier < 3:
            pool = [m for m in self._allowed_models() if min_tier <= m.tier <= 2]
            if pool:
                model = min(pool, key=lambda m: m.tier)
                return RoutingDecision(
                    stage=stage,
                    harness="python-verified-harness",
                    model=model,
                    reason=f"Low remaining budget clamped non-sensitive stage to <= tier 2 ({order_kind})",
                    is_sensitive=is_sensitive,
                    mandatory_min_tier=min_tier,
                    stage_budget_usd=stage_cap,
                )

        model = self._pick_by_min_tier(
            min_tier,
            prefer_distinct_from=prefer_distinct,
            excluded_providers=excluded_providers,
        )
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
            stage_budget_usd=stage_cap,
        )

    def estimate_cost_usd(
        self, model: ModelSpec, prompt_tokens: int, completion_tokens: int
    ) -> float:
        return round(
            (prompt_tokens * model.input_usd_per_million + completion_tokens * model.output_usd_per_million)
            / 1_000_000.0,
            8,
        )
