"""Configurable metered model gateway client with budget enforcement."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx

from harness.budget import BudgetGuard
from harness.config import HarnessConfig
from harness.ledger import LedgerRecorder
from harness.router import ModelSpec, StageRouter


@dataclass
class GatewayResponse:
    text: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    duration_ms: float


class ModelGatewayClient:
    """Calls OpenAI- or Anthropic-compatible gateway endpoints within run budget."""

    def __init__(
        self,
        config: HarnessConfig,
        budget_guard: BudgetGuard,
        ledger: LedgerRecorder,
        router: StageRouter,
    ) -> None:
        self.config = config
        self.budget_guard = budget_guard
        self.ledger = ledger
        self.router = router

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
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ) -> GatewayResponse:
        self.budget_guard.ensure_active(run_id)
        openai_url, _, api_key = self.resolve_endpoints(order_gateway)
        if not openai_url or not api_key:
            raise RuntimeError("No metered model gateway URL/API key configured")

        started = time.perf_counter()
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
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()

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
