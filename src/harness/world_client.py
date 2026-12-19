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

    def __init__(
        self,
        message: str,
        *,
        tool_name: str = "",
        retry_count: int = 0,
        retryable: bool = True,
    ) -> None:
        self.tool_name = tool_name
        self.retry_count = retry_count
        self.retryable = retryable
        super().__init__(message)


class NonRetryableWorldError(WorldClientError):
    """Raised on permanent tool/client errors (400, 401, 403, 404, invalid_args, out_of_stock, etc.)."""

    def __init__(
        self,
        message: str,
        *,
        tool_name: str = "",
        retry_count: int = 0,
    ) -> None:
        super().__init__(message, tool_name=tool_name, retry_count=retry_count, retryable=False)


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
        self.trace_dir = self.conversations_dir.parent / "deliveries" / "world_traces"
        self.product_id = product_id
        self.run_id = run_id
        self.expires_at = expires_at
        self._file_lock = threading.Lock()
        self._rpc_id = 0
        self._tool_names: set[str] | None = None
        self._ask_tool: str | None = None
        self.last_retry_count = 0
        self._http_client: httpx.AsyncClient | None = None

    def _get_http_client(self, timeout_seconds: float) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(
                timeout=timeout_seconds,
                limits=httpx.Limits(max_keepalive_connections=16, max_connections=32),
            )
        return self._http_client

    @classmethod
    def _sanitize_trace_value(cls, val: Any, *, field_name: str = "") -> Any:
        key_l = field_name.lower()
        if any(s in key_l for s in ("secret", "token", "authorization", "password", "api_key")):
            return "[REDACTED]"
        if key_l in {"email", "customer_email", "to", "recipient_email"}:
            return "[REDACTED_EMAIL]"
        if isinstance(val, dict):
            return {
                str(k): cls._sanitize_trace_value(v, field_name=str(k))
                for k, v in val.items()
            }
        if isinstance(val, list):
            return [cls._sanitize_trace_value(item, field_name=field_name) for item in val]
        if isinstance(val, str):
            for prefix in ("whsec_", "swrelay.v1.", "swanrun.v1.", "sk-or-v1-", "ghp_", "github_pat_"):
                if prefix in val:
                    return "[REDACTED]"
            return val[:1200] + ("..." if len(val) > 1200 else "")
        return val

    def _record_world_trace(self, entry: dict[str, Any]) -> None:
        try:
            self.trace_dir.mkdir(parents=True, exist_ok=True)
            target = self.trace_dir / f"{self.run_id}.jsonl"
            clean = self._sanitize_trace_value(entry)
            with self._file_lock:
                with target.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(clean) + "\n")
        except Exception:
            pass

    def is_token_expired(self, now_utc: datetime | None = None) -> bool:
        if not self.expires_at:
            return False
        exp = datetime.fromisoformat(self.expires_at.replace("Z", "+00:00"))
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        now = now_utc or datetime.now(timezone.utc)
        return now >= exp

    @staticmethod
    def _is_transient_message(text: str, status_val: Any = None) -> bool:
        if status_val in {429, 502, 503, 504, "unavailable", "timeout", "temporarily_unavailable"}:
            return True
        low = text.lower()
        return any(
            tok in low
            for tok in (
                "503",
                "502",
                "504",
                "429",
                "service_unavailable",
                "temporarily unavailable",
                "temporarily_unavailable",
                "timeout",
                "timed out",
                "rate_limit",
                "too many requests",
                "connection reset",
                "try again",
            )
        )

    @classmethod
    def _is_permanent_message(cls, text: str, status_val: Any = None) -> bool:
        if status_val in {400, 401, 403, 404, 422}:
            return True
        low = text.lower()
        return any(
            tok in low
            for tok in (
                "invalid_args",
                "invalid_params",
                "unauthorized",
                "forbidden",
                "not_found",
                "out_of_stock",
                "exceeds_remaining",
                "ticket_merged",
                "already_settled",
                "validation",
                "unknown_tool",
            )
        )

    async def _post_rpc(
        self,
        method: str,
        params: dict[str, Any],
        *,
        use_app_token: bool = False,
        max_attempts: int = 7,
        timeout_seconds: float = 20.0,
        deadline_seconds: float | None = None,
        expect_tool_envelope: bool = False,
        tool_label: str = "",
    ) -> Any:
        label = tool_label or method
        if self.is_token_expired():
            raise NonRetryableWorldError(
                f"World token expired at {self.expires_at}", tool_name=label
            )
        token = self.app_token if use_app_token else self.factory_token
        if not self.mcp_url or not token:
            raise NonRetryableWorldError(
                f"Missing mcp_url or token for RPC {method}", tool_name=label
            )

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

        started = time.perf_counter()
        last_err: Exception | None = None
        client = self._get_http_client(timeout_seconds)
        for attempt in range(1, max_attempts + 1):
            self.last_retry_count = attempt - 1
            try:
                resp = await client.post(self.mcp_url, headers=headers, json=rpc_payload, timeout=timeout_seconds)
                if resp.status_code in {400, 401, 403, 404, 422}:
                    raise NonRetryableWorldError(
                        f"Permanent HTTP {resp.status_code} calling {label}",
                        tool_name=label,
                        retry_count=attempt - 1,
                    )
                if resp.status_code == 429 or 500 <= resp.status_code < 600:
                    raise WorldClientError(
                        f"Transient HTTP {resp.status_code} from {label}",
                        tool_name=label,
                        retry_count=attempt - 1,
                        retryable=True,
                    )
                resp.raise_for_status()
                if not (resp.text or "").strip():
                    raise WorldClientError(
                        f"Empty HTTP response body from {label}",
                        tool_name=label,
                        retry_count=attempt - 1,
                        retryable=True,
                    )
                data = self._parse_mcp_response(resp, tool_name=label, retry_count=attempt - 1)
                if isinstance(data, dict) and data.get("isError"):
                    text_err = self._extract_text(data)
                    if self._is_transient_message(text_err):
                        raise WorldClientError(
                            f"Transient tool error in {label}: {text_err}",
                            tool_name=label,
                            retry_count=attempt - 1,
                            retryable=True,
                        )
                    raise NonRetryableWorldError(
                        f"Tool {label} returned error: {text_err}",
                        tool_name=label,
                        retry_count=attempt - 1,
                    )
                if expect_tool_envelope:
                    return self._unwrap_result(data, tool_name=label, retry_count=attempt - 1)
                return data
            except NonRetryableWorldError:
                raise
            except (httpx.TimeoutException, httpx.TransportError, WorldClientError) as exc:
                if isinstance(exc, WorldClientError):
                    last_err = WorldClientError(
                        str(exc), tool_name=label, retry_count=attempt - 1, retryable=True
                    )
                else:
                    if isinstance(exc, httpx.TransportError):
                        self._http_client = None
                        client = self._get_http_client(timeout_seconds)
                    last_err = WorldClientError(
                        f"{type(exc).__name__} calling {label}: {exc}",
                        tool_name=label,
                        retry_count=attempt - 1,
                        retryable=True,
                    )
                if attempt == max_attempts:
                    break
                delay = min(0.5 * (2 ** (attempt - 1)), 3.5)
                if deadline_seconds is not None:
                    remaining = deadline_seconds - (time.perf_counter() - started)
                    if remaining <= 0.05:
                        break
                    delay = min(delay, max(0.01, remaining - 0.05))
                await asyncio.sleep(delay)

        assert last_err is not None
        if isinstance(last_err, WorldClientError):
            raise WorldClientError(
                f"RPC {label} failed after {max_attempts} attempts: {last_err}",
                tool_name=label,
                retry_count=self.last_retry_count,
                retryable=True,
            )
        raise WorldClientError(
            f"RPC {label} failed after {max_attempts} attempts: {last_err}",
            tool_name=label,
            retry_count=self.last_retry_count,
            retryable=True,
        )

    async def list_world_tools(self, *, use_app_token: bool = False) -> list[dict[str, Any]]:
        """Dynamically discover scenario service schemas via MCP tools/list."""
        res = await self._post_rpc(
            "tools/list", {}, use_app_token=use_app_token, max_attempts=7, timeout_seconds=45.0, tool_label="tools/list"
        )
        if isinstance(res, dict) and isinstance(res.get("tools"), list):
            tools = list(res["tools"])
            self._tool_names = {str(t.get("name", "")) for t in tools if isinstance(t, dict) and t.get("name")}
            try:
                self.trace_dir.mkdir(parents=True, exist_ok=True)
                schema_path = self.trace_dir / f"{self.run_id}_tools.json"
                if not schema_path.exists():
                    with self._file_lock:
                        if not schema_path.exists():
                            schema_path.write_text(
                                json.dumps(self._sanitize_trace_value(tools), indent=2),
                                encoding="utf-8",
                            )
            except Exception:
                pass
            return tools
        return []

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        use_app_token: bool = False,
        max_attempts: int = 7,
        timeout_seconds: float = 20.0,
        deadline_seconds: float | None = None,
    ) -> Any:
        # Strict token separation guard
        if tool_name in FACTORY_ONLY_TOOLS and use_app_token:
            raise NonRetryableWorldError(
                f"Security violation: {tool_name} must never use app_token",
                tool_name=tool_name,
            )
        args = arguments or {}
        try:
            eff_deadline = deadline_seconds if deadline_seconds is not None else (20.0 if use_app_token else None)
            eff_attempts = min(max_attempts, 5) if use_app_token else max_attempts
            res = await self._post_rpc(
                "tools/call",
                {"name": tool_name, "arguments": args},
                use_app_token=use_app_token,
                max_attempts=eff_attempts,
                timeout_seconds=timeout_seconds,
                deadline_seconds=eff_deadline,
                expect_tool_envelope=True,
                tool_label=tool_name,
            )
            self._record_world_trace(
                {
                    "timestamp": utc_now_iso(),
                    "run_id": self.run_id,
                    "product_id": self.product_id,
                    "tool_name": tool_name,
                    "use_app_token": use_app_token,
                    "retry_count": self.last_retry_count,
                    "arguments": args,
                    "ok": True,
                    "result": res,
                }
            )
            return res
        except Exception as exc:
            self._record_world_trace(
                {
                    "timestamp": utc_now_iso(),
                    "run_id": self.run_id,
                    "product_id": self.product_id,
                    "tool_name": tool_name,
                    "use_app_token": use_app_token,
                    "retry_count": getattr(exc, "retry_count", self.last_retry_count),
                    "arguments": args,
                    "ok": False,
                    "error": str(exc),
                }
            )
            raise

    @classmethod
    def _parse_mcp_response(
        cls, resp: httpx.Response, *, tool_name: str = "", retry_count: int = 0
    ) -> dict[str, Any]:
        ctype = resp.headers.get("content-type", "")
        if "text/event-stream" in ctype:
            for line in reversed(resp.text.splitlines()):
                if line.startswith("data:"):
                    raw = line[5:].strip()
                    if raw:
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict) and "error" in parsed and parsed["error"] is not None:
                            cls._raise_jsonrpc_error(parsed["error"], tool_name=tool_name, retry_count=retry_count)
                        return parsed.get("result", parsed)
        try:
            body = resp.json()
        except Exception as exc:
            if not (resp.text or "").strip():
                raise WorldClientError(
                    f"Empty response body from {tool_name}",
                    tool_name=tool_name,
                    retry_count=retry_count,
                    retryable=True,
                ) from exc
            return {"content": [{"type": "text", "text": resp.text}]}
        if isinstance(body, dict) and "error" in body and body["error"] is not None:
            cls._raise_jsonrpc_error(body["error"], tool_name=tool_name, retry_count=retry_count)
        return body.get("result", body) if isinstance(body, dict) else {"raw": body}

    @classmethod
    def _raise_jsonrpc_error(cls, err_obj: Any, *, tool_name: str = "", retry_count: int = 0) -> None:
        code = err_obj.get("code") if isinstance(err_obj, dict) else None
        msg = json.dumps(err_obj)
        if code in {-32600, -32601, -32602} or (cls._is_permanent_message(msg) and not cls._is_transient_message(msg)):
            raise NonRetryableWorldError(
                f"JSON-RPC error from {tool_name}: {msg}",
                tool_name=tool_name,
                retry_count=retry_count,
            )
        raise WorldClientError(
            f"Transient JSON-RPC error from {tool_name}: {msg}",
            tool_name=tool_name,
            retry_count=retry_count,
            retryable=True,
        )

    @staticmethod
    def _extract_text(result: dict[str, Any]) -> str:
        content = result.get("content", [])
        parts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
        return "\n".join(parts) if parts else json.dumps(result)

    @classmethod
    def _check_error_envelope(
        cls, obj: Any, *, tool_name: str = "", retry_count: int = 0
    ) -> None:
        if not isinstance(obj, dict):
            return
        status_val = obj.get("status")
        err_val = obj.get("error")
        resp_obj = obj.get("response") if isinstance(obj.get("response"), dict) else None
        resp_err = resp_obj.get("error") if resp_obj else None
        resp_status = resp_obj.get("status") if resp_obj else None
        has_error_envelope = (
            obj.get("ok") is False
            or (err_val is not None and err_val != "")
            or status_val in {429, 502, 503, 504, "unavailable", "error"}
            or (resp_err is not None and resp_err != "")
            or resp_status in {429, 502, 503, 504, "unavailable", "error"}
        )
        if has_error_envelope:
            err_txt = json.dumps(obj)
            eff_status = (
                status_val
                if status_val in {429, 502, 503, 504, "unavailable", "error"}
                else resp_status
            )
            if cls._is_transient_message(err_txt, eff_status):
                raise WorldClientError(
                    f"Transient tool envelope error from {tool_name}: {err_txt}",
                    tool_name=tool_name,
                    retry_count=retry_count,
                    retryable=True,
                )
            raise NonRetryableWorldError(
                f"Tool {tool_name} returned error: {err_txt}",
                tool_name=tool_name,
                retry_count=retry_count,
            )

    @classmethod
    def _unwrap_result(
        cls, result: Any, *, tool_name: str = "", retry_count: int = 0
    ) -> Any:
        unwrapped: Any = result
        if isinstance(result, dict):
            if "structuredContent" in result and result["structuredContent"] is not None:
                unwrapped = result["structuredContent"]
            elif "content" in result:
                text = cls._extract_text(result)
                if not text.strip():
                    raise WorldClientError(
                        f"Empty tool text content from {tool_name}",
                        tool_name=tool_name,
                        retry_count=retry_count,
                        retryable=True,
                    )
                try:
                    unwrapped = json.loads(text)
                except json.JSONDecodeError:
                    return text
            elif "raw" in result and result["raw"] is None:
                raise WorldClientError(
                    f"Empty raw response from {tool_name}",
                    tool_name=tool_name,
                    retry_count=retry_count,
                    retryable=True,
                )

        for _ in range(5):
            if not isinstance(unwrapped, dict):
                break
            cls._check_error_envelope(unwrapped, tool_name=tool_name, retry_count=retry_count)
            if (
                "data" in unwrapped
                and unwrapped.get("data") is not None
                and ("ok" in unwrapped or "error" in unwrapped or "grade" in unwrapped)
            ):
                unwrapped = unwrapped["data"]
                continue
            if (
                "response" in unwrapped
                and unwrapped.get("response") is not None
                and ("status" in unwrapped or "tool" in unwrapped or "replayed" in unwrapped)
            ):
                unwrapped = unwrapped["response"]
                continue
            break

        if isinstance(unwrapped, dict):
            cls._check_error_envelope(unwrapped, tool_name=tool_name, retry_count=retry_count)
        return unwrapped

    async def world_brief(self) -> Any:
        names = self._tool_names or set()
        if "view" in names and "world_brief" not in names:
            self._ask_tool = "ask_person"
            return await self.call_tool("view", {}, use_app_token=False, max_attempts=5, timeout_seconds=45.0)
        if "world_brief" in names and "view" not in names:
            self._ask_tool = "world_ask"
            return await self.call_tool("world_brief", {}, use_app_token=False, max_attempts=5, timeout_seconds=45.0)

        # Heuristic when tools/list only listed scenario domain tools
        prefer_view = "simhours.10academy.org" in self.mcp_url
        first, second = ("view", "world_brief") if prefer_view else ("world_brief", "view")
        try:
            res = await self.call_tool(first, {}, use_app_token=False, max_attempts=5, timeout_seconds=45.0)
            if isinstance(res, dict) and any(k in res for k in ("people", "personas", "brief", "request_text", "phase")):
                self._ask_tool = "ask_person" if first == "view" else "world_ask"
                return res
        except WorldClientError:
            if names and second not in names:
                raise
        res2 = await self.call_tool(second, {}, use_app_token=False, max_attempts=3, timeout_seconds=30.0)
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
                    "ask_person",
                    {"persona_id": person_id, "question": q_clamped},
                    use_app_token=False,
                    max_attempts=3,
                    timeout_seconds=45.0,
                    deadline_seconds=50.0,
                )
            except WorldClientError:
                if names and "world_ask" not in names:
                    raise
                answer = await self.call_tool(
                    "world_ask",
                    {"person_id": person_id, "question": q_clamped},
                    use_app_token=False,
                    max_attempts=3,
                    timeout_seconds=30.0,
                    deadline_seconds=35.0,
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
