"""Sim Hours World MCP client with transient error retries and conversation logging."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from harness.db import utc_now_iso


class WorldClientError(RuntimeError):
    """Raised when a World MCP tool call fails permanently."""


class WorldClient:
    """Stateless JSON-RPC MCP client for Sim Hours world endpoints."""

    def __init__(
        self,
        *,
        mcp_url: str,
        factory_token: str,
        app_token: str,
        conversations_dir: Path,
        product_id: str,
        run_id: str,
    ) -> None:
        self.mcp_url = mcp_url
        self.factory_token = factory_token
        self.app_token = app_token
        self.conversations_dir = conversations_dir
        self.conversations_dir.mkdir(parents=True, exist_ok=True)
        self.product_id = product_id
        self.run_id = run_id
        self._file_lock = threading.Lock()
        self._rpc_id = 0

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        use_app_token: bool = False,
        max_attempts: int = 4,
        timeout_seconds: float = 20.0,
    ) -> Any:
        token = self.app_token if use_app_token else self.factory_token
        if not self.mcp_url or not token:
            raise WorldClientError(f"Missing mcp_url or token for tool {tool_name}")

        self._rpc_id += 1
        rpc_payload = {
            "jsonrpc": "2.0",
            "id": self._rpc_id,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments or {}},
        }
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }

        last_err: Exception | None = None
        async with httpx.AsyncClient(timeout=timeout_seconds) as client:
            for attempt in range(1, max_attempts + 1):
                try:
                    resp = await client.post(self.mcp_url, headers=headers, json=rpc_payload)
                    if resp.status_code in {502, 503, 504, 429}:
                        raise WorldClientError(
                            f"Transient HTTP {resp.status_code} from {tool_name}"
                        )
                    resp.raise_for_status()
                    data = self._parse_mcp_response(resp)
                    if isinstance(data, dict) and data.get("isError"):
                        text_err = self._extract_text(data)
                        if "503" in text_err or "temporarily unavailable" in text_err.lower():
                            raise WorldClientError(f"Transient tool error in {tool_name}: {text_err}")
                        raise WorldClientError(f"Tool {tool_name} returned error: {text_err}")
                    return self._unwrap_result(data)
                except (httpx.TimeoutException, httpx.TransportError, WorldClientError) as exc:
                    last_err = exc
                    if attempt == max_attempts:
                        break
                    # Exponential backoff with cap (fits inside 60s delivery deadline)
                    await asyncio.sleep(min(0.25 * (2 ** (attempt - 1)), 2.0))

        raise WorldClientError(f"Tool {tool_name} failed after {max_attempts} attempts: {last_err}")

    @staticmethod
    def _parse_mcp_response(resp: httpx.Response) -> dict[str, Any]:
        ctype = resp.headers.get("content-type", "")
        if "text/event-stream" in ctype:
            # Extract last JSON data line from SSE stream
            for line in reversed(resp.text.splitlines()):
                if line.startswith("data:"):
                    raw = line[5:].strip()
                    if raw:
                        return json.loads(raw).get("result", json.loads(raw))
        body = resp.json()
        if "error" in body:
            raise WorldClientError(f"JSON-RPC error: {body['error']}")
        return body.get("result", body)

    @staticmethod
    def _extract_text(result: dict[str, Any]) -> str:
        content = result.get("content", [])
        parts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
        return "\n".join(parts) if parts else json.dumps(result)

    @classmethod
    def _unwrap_result(cls, result: Any) -> Any:
        if not isinstance(result, dict):
            return result
        if "structuredContent" in result and result["structuredContent"] is not None:
            return result["structuredContent"]
        text = cls._extract_text(result)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text

    async def world_brief(self) -> Any:
        return await self.call_tool("world_brief", {})

    async def world_ask(self, person_id: str, question: str) -> Any:
        started = time.perf_counter()
        answer = await self.call_tool(
            "world_ask", {"person_id": person_id, "question": question}
        )
        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        entry = {
            "timestamp": utc_now_iso(),
            "run_id": self.run_id,
            "product_id": self.product_id,
            "person_id": person_id,
            "question": question,
            "answer": answer,
            "duration_ms": duration_ms,
        }
        log_path = self.conversations_dir / f"{self.product_id}_{self.run_id}.jsonl"
        with self._file_lock:
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")
        return answer

    async def world_clock(self, *, use_app_token: bool = False) -> Any:
        return await self.call_tool("world_clock", {}, use_app_token=use_app_token)

    async def practice_reset(self) -> Any:
        return await self.call_tool("practice_reset", {})

    async def mark_build_complete(self, order_id: str, release: dict[str, Any]) -> Any:
        return await self.call_tool(
            "mark_build_complete", {"order_id": order_id, "release": release}
        )

    async def report_change_live(
        self, order_id: str, version: str, commit_sha: str
    ) -> Any:
        return await self.call_tool(
            "report_change_live",
            {"order_id": order_id, "version": version, "commit_sha": commit_sha},
        )
