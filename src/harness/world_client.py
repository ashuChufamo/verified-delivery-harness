"""Sim Hours World MCP client with strict token separation, dynamic tools/list, and 503 retries."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from harness.db import utc_now_iso

FACTORY_ONLY_TOOLS = frozenset(
    {
        "view",
        "ask_person",
        "world_brief",
        "world_ask",
        "practice_reset",
        "mark_build_complete",
        "report_change_live",
    }
)


class WorldClientError(RuntimeError):
    """Raised when a World MCP tool call fails."""


class NonRetryableWorldError(WorldClientError):
    """Raised on permanent tool/client errors (401, invalid_args, out_of_stock, etc.)."""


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
        expires_at: str | None = None,
    ) -> None:
        self.mcp_url = mcp_url
        self.factory_token = factory_token
        self.app_token = app_token
        self.conversations_dir = conversations_dir
        self.conversations_dir.mkdir(parents=True, exist_ok=True)
        self.product_id = product_id
        self.run_id = run_id
        self.expires_at = expires_at
        self._file_lock = threading.Lock()
        self._rpc_id = 0
        self._tool_names: set[str] | None = None
        self._ask_tool: str | None = None

    def is_token_expired(self, now_utc: datetime | None = None) -> bool:
        if not self.expires_at:
            return False
        exp = datetime.fromisoformat(self.expires_at.replace("Z", "+00:00"))
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        now = now_utc or datetime.now(timezone.utc)
        return now >= exp

    async def _post_rpc(
        self,
        method: str,
        params: dict[str, Any],
        *,
        use_app_token: bool = False,
        max_attempts: int = 4,
        timeout_seconds: float = 20.0,
    ) -> Any:
        if self.is_token_expired():
            raise WorldClientError(f"World token expired at {self.expires_at}")
        token = self.app_token if use_app_token else self.factory_token
        if not self.mcp_url or not token:
            raise WorldClientError(f"Missing mcp_url or token for RPC {method}")

        self._rpc_id += 1
        rpc_payload = {
            "jsonrpc": "2.0",
            "id": self._rpc_id,
            "method": method,
            "params": params,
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
                    if resp.status_code == 401:
                        raise NonRetryableWorldError(f"Unauthorized (401) calling {method}")
                    if resp.status_code in {429, 502, 503, 504}:
                        raise WorldClientError(
                            f"Transient HTTP {resp.status_code} from {method}"
                        )
                    resp.raise_for_status()
                    data = self._parse_mcp_response(resp)
                    if isinstance(data, dict) and data.get("isError"):
                        text_err = self._extract_text(data)
                        if "503" in text_err or "temporarily unavailable" in text_err.lower():
                            raise WorldClientError(f"Transient tool error in {method}: {text_err}")
                        raise NonRetryableWorldError(f"Tool {method} returned error: {text_err}")
                    return data
                except NonRetryableWorldError:
                    raise
                except (httpx.TimeoutException, httpx.TransportError, WorldClientError) as exc:
                    last_err = exc
                    if attempt == max_attempts:
                        break
                    await asyncio.sleep(min(0.25 * (2 ** (attempt - 1)), 2.0))

        raise WorldClientError(f"RPC {method} failed after {max_attempts} attempts: {last_err}")

    async def list_world_tools(self, *, use_app_token: bool = False) -> list[dict[str, Any]]:
        """Dynamically discover scenario service schemas via MCP tools/list."""
        res = await self._post_rpc("tools/list", {}, use_app_token=use_app_token)
        if isinstance(res, dict) and isinstance(res.get("tools"), list):
            tools = list(res["tools"])
            self._tool_names = {str(t.get("name", "")) for t in tools if isinstance(t, dict) and t.get("name")}
            return tools
        return []

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        use_app_token: bool = False,
        max_attempts: int = 4,
        timeout_seconds: float = 20.0,
    ) -> Any:
        # Strict token separation guard
        if tool_name in FACTORY_ONLY_TOOLS and use_app_token:
            raise WorldClientError(f"Security violation: {tool_name} must never use app_token")
        data = await self._post_rpc(
            "tools/call",
            {"name": tool_name, "arguments": arguments or {}},
            use_app_token=use_app_token,
            max_attempts=max_attempts,
            timeout_seconds=timeout_seconds,
        )
        return self._unwrap_result(data)

    @staticmethod
    def _parse_mcp_response(resp: httpx.Response) -> dict[str, Any]:
        ctype = resp.headers.get("content-type", "")
        if "text/event-stream" in ctype:
            for line in reversed(resp.text.splitlines()):
                if line.startswith("data:"):
                    raw = line[5:].strip()
                    if raw:
                        parsed = json.loads(raw)
                        return parsed.get("result", parsed)
        try:
            body = resp.json()
        except Exception:
            return {"content": [{"type": "text", "text": resp.text}]}
        if isinstance(body, dict) and "error" in body:
            raise WorldClientError(f"JSON-RPC error: {body['error']}")
        return body.get("result", body) if isinstance(body, dict) else {"raw": body}

    @staticmethod
    def _extract_text(result: dict[str, Any]) -> str:
        content = result.get("content", [])
        parts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
        return "\n".join(parts) if parts else json.dumps(result)

    @classmethod
    def _unwrap_result(cls, result: Any) -> Any:
        unwrapped: Any = result
        if isinstance(result, dict):
            if "structuredContent" in result and result["structuredContent"] is not None:
                unwrapped = result["structuredContent"]
            else:
                text = cls._extract_text(result)
                try:
                    unwrapped = json.loads(text)
                except json.JSONDecodeError:
                    return text
        if isinstance(unwrapped, dict) and "data" in unwrapped and (
            "ok" in unwrapped or "error" in unwrapped or "grade" in unwrapped
        ):
            if unwrapped.get("ok") is False:
                err_txt = json.dumps(unwrapped)
                if "503" in err_txt or "temporarily unavailable" in err_txt.lower():
                    raise WorldClientError(f"Transient tool envelope error: {err_txt}")
                raise NonRetryableWorldError(f"Tool returned error: {err_txt}")
            if unwrapped.get("data") is not None:
                return unwrapped["data"]
        return unwrapped

    async def world_brief(self) -> Any:
        names = self._tool_names or set()
        if "view" in names and "world_brief" not in names:
            self._ask_tool = "ask_person"
            return await self.call_tool("view", {}, use_app_token=False)
        if "world_brief" in names and "view" not in names:
            self._ask_tool = "world_ask"
            return await self.call_tool("world_brief", {}, use_app_token=False)

        # Heuristic when tools/list only listed scenario domain tools
        prefer_view = "simhours.10academy.org" in self.mcp_url
        first, second = ("view", "world_brief") if prefer_view else ("world_brief", "view")
        try:
            res = await self.call_tool(first, {}, use_app_token=False)
            if isinstance(res, dict) and any(k in res for k in ("people", "personas", "brief", "request_text", "phase")):
                self._ask_tool = "ask_person" if first == "view" else "world_ask"
                return res
        except WorldClientError:
            pass
        res2 = await self.call_tool(second, {}, use_app_token=False)
        self._ask_tool = "ask_person" if second == "view" else "world_ask"
        return res2

    async def world_ask(self, person_id: str, question: str) -> Any:
        started = time.perf_counter()
        q_clamped = question[:500]
        names = self._tool_names or set()
        use_ask_person = (
            self._ask_tool == "ask_person"
            or ("ask_person" in names and "world_ask" not in names)
            or (self._ask_tool is None and "simhours.10academy.org" in self.mcp_url)
        )
        if not use_ask_person:
            answer = await self.call_tool(
                "world_ask", {"person_id": person_id, "question": q_clamped}, use_app_token=False
            )
        else:
            try:
                answer = await self.call_tool(
                    "ask_person", {"persona_id": person_id, "question": q_clamped}, use_app_token=False
                )
            except WorldClientError:
                answer = await self.call_tool(
                    "world_ask", {"person_id": person_id, "question": q_clamped}, use_app_token=False
                )
        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        entry = {
            "timestamp": utc_now_iso(),
            "run_id": self.run_id,
            "product_id": self.product_id,
            "person_id": person_id,
            "question": q_clamped,
            "answer": answer,
            "duration_ms": duration_ms,
        }
        log_path = self.conversations_dir / f"{self.product_id}_{self.run_id}.jsonl"
        with self._file_lock:
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")
        return answer

    async def world_clock(self, *, use_app_token: bool = False) -> Any:
        if self._tool_names is not None and "view" in self._tool_names and "world_clock" not in self._tool_names:
            return await self.call_tool("view", {}, use_app_token=use_app_token)
        return await self.call_tool("world_clock", {}, use_app_token=use_app_token)

    async def practice_reset(self) -> Any:
        return await self.call_tool("practice_reset", {}, use_app_token=False)

    async def mark_build_complete(self, order_id: str, release: dict[str, Any]) -> Any:
        return await self.call_tool(
            "mark_build_complete", {"order_id": order_id, "release": release}, use_app_token=False
        )

    async def report_change_live(
        self,
        order_id: str,
        version: str,
        commit_sha: str,
        endpoints: dict[str, str] | None = None,
    ) -> Any:
        args: dict[str, Any] = {"order_id": order_id, "version": version, "commit_sha": commit_sha}
        if endpoints:
            args["endpoints"] = endpoints
        return await self.call_tool("report_change_live", args, use_app_token=False)
