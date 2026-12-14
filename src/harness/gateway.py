"""Configurable metered model gateway client with allowlist, stage budgets, retries, and cooldown."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import httpx

from harness.budget import BudgetExceededError, BudgetGuard
from harness.config import HarnessConfig
from harness.ledger import LedgerRecorder
from harness.router import ModelSpec, StageRouter


class GatewayError(RuntimeError):
    """Structured gateway failure with stage, model, and cause."""

    def __init__(self, *, stage: str, model: str, code: str, message: str) -> None:
        super().__init__(f"[{code}] stage={stage} model={model}: {message}")
        self.stage = stage
        self.model = model
        self.code = code
        self.message = message


@dataclass
class GatewayResponse:
    text: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    duration_ms: float


class ModelGatewayClient:
    """Calls OpenAI-compatible gateway endpoints with allowlist, stage budget, retry, and cooldown."""

    def __init__(
        self,
        config: HarnessConfig,
        budget_guard: BudgetGuard,
        ledger: LedgerRecorder,
        router: StageRouter,
        cooldown_seconds: float = 30.0,
    ) -> None:
        self.config = config
        self.budget_guard = budget_guard
        self.ledger = ledger
        self.router = router
        self.cooldown_seconds = cooldown_seconds
        self._provider_cooldown_until: dict[str, float] = {}
        self._stage_spend: dict[tuple[str, str], float] = {}

    def is_provider_in_cooldown(self, provider: str, now_ts: float | None = None) -> bool:
        t = time.time() if now_ts is None else now_ts
        return self._provider_cooldown_until.get(provider, 0.0) > t

    def trigger_cooldown(self, provider: str, now_ts: float | None = None) -> None:
        t = time.time() if now_ts is None else now_ts
        self._provider_cooldown_until[provider] = t + self.cooldown_seconds

    def resolve_endpoints(
        self, order_gateway: dict[str, Any] | None = None
    ) -> tuple[str, str, str]:
        gw = order_gateway or {}
        openai_url = (
            gw.get("openai_base_url")
            or gw.get("SIMHOURS_MODEL_OPENAI_BASE_URL")
            or self.config.model_openai_base_url
        )
        anthropic_url = (
            gw.get("anthropic_base_url")
            or gw.get("SIMHOURS_MODEL_ANTHROPIC_BASE_URL")
            or self.config.model_anthropic_base_url
        )
        api_key = (
            gw.get("api_key")
            or gw.get("SIMHOURS_MODEL_API_KEY")
            or self.config.model_api_key
        )
        return str(openai_url or "").rstrip("/"), str(anthropic_url or "").rstrip("/"), str(api_key or "")

    async def complete(
        self,
        *,
        run_id: str,
        order_id: str,
        product_id: str,
        stage: str,
        model: ModelSpec,
        messages: list[dict[str, str]],
        order_gateway: dict[str, Any] | None = None,
        order_kind: str = "new_product",
        stage_budget_usd: float | None = None,
        temperature: float = 0.0,
        max_tokens: int = 1024,
        max_retries: int = 2,
    ) -> GatewayResponse:
        if model.model_id not in self.router.allowlist:
            raise GatewayError(
                stage=stage,
                model=model.model_id,
                code="model_not_allowlisted",
                message="Model is outside StageRouter allowlist",
            )

        if self.is_provider_in_cooldown(model.provider):
            raise GatewayError(
                stage=stage,
                model=model.model_id,
                code="provider_cooldown",
                message=f"Provider {model.provider} is in quota cooldown",
            )

        budget_state = self.budget_guard.ensure_active(run_id)
        avail = self.router.available_budget_for_order(
            total_budget_usd=float(budget_state["budget_usd"]),
            spent_usd=float(budget_state["spent_usd"]),
            order_kind=order_kind,
        )
        if avail <= 0.0:
            raise BudgetExceededError(
                f"Available non-reserved budget exhausted for {order_kind} on run {run_id}"
            )

        cap = stage_budget_usd if stage_budget_usd is not None else self.router.stage_budgets_usd.get(stage, 0.50)
        spent_stage = self._stage_spend.get((order_id, stage), 0.0)
        if spent_stage >= cap > 0.0:
            raise GatewayError(
                stage=stage,
                model=model.model_id,
                code="stage_budget_exceeded",
                message=f"Stage spend ${spent_stage:.4f} >= stage budget ${cap:.4f}",
            )

        openai_url, _, api_key = self.resolve_endpoints(order_gateway)
        if not openai_url or not api_key:
            raise GatewayError(
                stage=stage,
                model=model.model_id,
                code="missing_gateway_config",
                message="No metered model gateway URL/API key configured",
            )

        url = f"{openai_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model.model_id,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }

        last_err: Exception | None = None
        started = time.perf_counter()
        data: dict[str, Any] | None = None
        async with httpx.AsyncClient(timeout=30.0) as client:
            for attempt in range(max_retries + 1):
                try:
                    resp = await client.post(url, headers=headers, json=payload)
                    if resp.status_code == 429:
                        self.trigger_cooldown(model.provider)
                        raise GatewayError(
                            stage=stage,
                            model=model.model_id,
                            code="quota_exhausted_429",
                            message="Rate limit / quota exhausted; provider cooldown triggered",
                        )
                    if resp.status_code in {500, 502, 503, 504}:
                        raise RuntimeError(f"Transient gateway HTTP {resp.status_code}")
                    resp.raise_for_status()
                    data = resp.json()
                    break
                except GatewayError:
                    raise
                except Exception as exc:
                    last_err = exc
                    if attempt == max_retries:
                        break
                    await asyncio.sleep(0.1 * (attempt + 1))

        if data is None:
            self.ledger.record_stage(
                run_id=run_id,
                order_id=order_id,
                product_id=product_id,
                stage=stage,
                harness="python-verified-harness",
                model=model.model_id,
                cost_usd=0.0,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                outcome="gateway_error",
                metadata={"error": str(last_err)},
            )
            raise GatewayError(
                stage=stage,
                model=model.model_id,
                code="gateway_call_failed",
                message=str(last_err),
            )

        duration_ms = (time.perf_counter() - started) * 1000.0
        usage = data.get("usage", {})
        prompt_tokens = int(usage.get("prompt_tokens", 0))
        completion_tokens = int(usage.get("completion_tokens", 0))
        cost_usd = float(
            usage.get(
                "cost_usd",
                self.router.estimate_cost_usd(model, prompt_tokens, completion_tokens),
            )
        )
        self._stage_spend[(order_id, stage)] = spent_stage + cost_usd
        self.budget_guard.record_spend(run_id, cost_usd)
        self.ledger.record_stage(
            run_id=run_id,
            order_id=order_id,
            product_id=product_id,
            stage=stage,
            harness="python-verified-harness",
            model=model.model_id,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=cost_usd,
            duration_ms=duration_ms,
            outcome="ok",
        )
        text = data["choices"][0]["message"]["content"]
        return GatewayResponse(
            text=text,
            model=model.model_id,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=cost_usd,
            duration_ms=duration_ms,
        )
