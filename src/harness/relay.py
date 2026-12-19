"""Sim Hours Relay transport worker (`endpoint_inbox_next` -> ack -> local dispatch -> `endpoint_reply`)."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Awaitable, Callable

import httpx

from harness.runtime_manager import DeliveryBoundaryError

logger = logging.getLogger(__name__)

ToolInvoker = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]
WebhookInvoker = Callable[[dict[str, Any], str], Awaitable[dict[str, Any]]]


class RelayClient:
    """Stateless JSON-RPC MCP client for `https://simhours.10academy.org/api/mcp/relay`."""

    def __init__(self, relay_url: str, relay_key: str) -> None:
        self.relay_url = relay_url
        self.relay_key = relay_key
        self._rpc_id = 0
        self._poll_client: httpx.AsyncClient | None = None
        self._reply_client: httpx.AsyncClient | None = None

    def _get_client(self, *, is_poll: bool) -> httpx.AsyncClient:
        attr = "_poll_client" if is_poll else "_reply_client"
        cli: httpx.AsyncClient | None = getattr(self, attr)
        if cli is None or cli.is_closed:
            cli = httpx.AsyncClient(
                limits=httpx.Limits(max_keepalive_connections=16, max_connections=32, keepalive_expiry=30.0),
            )
            setattr(self, attr, cli)
        return cli

    async def aclose_poll(self) -> None:
        if self._poll_client is not None and not self._poll_client.is_closed:
            await self._poll_client.aclose()
            self._poll_client = None

    async def aclose(self) -> None:
        await self.aclose_poll()
        if self._reply_client is not None and not self._reply_client.is_closed:
            await self._reply_client.aclose()
            self._reply_client = None

    async def call_tool(
        self, name: str, arguments: dict[str, Any], *, timeout_seconds: float = 35.0
    ) -> Any:
        self._rpc_id += 1
        payload = {
            "jsonrpc": "2.0",
            "id": self._rpc_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        headers = {
            "Authorization": f"Bearer {self.relay_key}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        is_poll = name == "endpoint_inbox_next"
        client = self._get_client(is_poll=is_poll)
        resp = await client.post(self.relay_url, headers=headers, json=payload, timeout=timeout_seconds)
        resp.raise_for_status()
        ctype = resp.headers.get("content-type", "")
        if "text/event-stream" in ctype:
            body: dict[str, Any] = {}
            for line in reversed(resp.text.splitlines()):
                if line.startswith("data:") and line[5:].strip():
                    body = json.loads(line[5:].strip())
                    break
        else:
            body = resp.json()
        if isinstance(body, dict) and "error" in body:
            raise RuntimeError(f"Relay RPC error: {body['error']}")
        res = body.get("result", body) if isinstance(body, dict) else {}
        if isinstance(res, dict) and res.get("structuredContent") is not None:
            return res["structuredContent"]
        content = res.get("content") if isinstance(res, dict) else None
        if isinstance(content, list) and content:
            text = "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"text": text}
        return res


async def handle_relay_item(
    *,
    client: RelayClient,
    item: dict[str, Any],
    invoke_tool: ToolInvoker,
    invoke_webhook: WebhookInvoker,
    harness_version: str,
) -> None:
    """Acknowledge, process once, and reply to a single Relay inbox item."""
    t_start = time.perf_counter()
    msg_id = str(item.get("message_id") or item.get("id") or "")
    if not msg_id:
        return

    kind = str(item.get("kind") or "call")
    tool_hint = str(item.get("tool") or item.get("name") or (item.get("params") or {}).get("name") or "")
    print(f"[relay] recv msg_id={msg_id} kind={kind!r} tool={tool_hint!r} keys={sorted(item.keys())}", flush=True)

    ack_task = asyncio.create_task(
        client.call_tool("endpoint_inbox_ack", {"message_id": msg_id}, timeout_seconds=15.0)
    )
    fast_overlap = kind in {"health", "probe"} or tool_hint in {"describe", "order_status", "submit_order"}
    if not fast_overlap:
        ack = await ack_task
        if isinstance(ack, dict) and ack.get("acked") is False:
            return
    try:
        if kind in {"health", "probe"} and not tool_hint:
            output = await invoke_tool("describe", {})
        elif kind == "webhook":
            ev_payload = (
                item.get("webhook")
                or item.get("event")
                or item.get("payload")
                or item.get("body")
                or item
            )
            if isinstance(ev_payload, str):
                ev_payload = json.loads(ev_payload)
            wh_id = str(item.get("webhook_id") or ev_payload.get("webhook_id") or msg_id)
            output = {"received": True, **(await invoke_webhook(dict(ev_payload), wh_id))}
        else:
            tool_name = str(item.get("tool") or item.get("name") or "")
            raw_args = item.get("arguments") or item.get("args") or item.get("input") or {}
            if not tool_name and isinstance(item.get("params"), dict):
                tool_name = str(item["params"].get("name") or "")
                raw_args = item["params"].get("arguments") or raw_args
            if not tool_name and isinstance(item.get("request"), dict):
                req_obj = item["request"]
                tool_name = str(req_obj.get("tool") or req_obj.get("name") or (req_obj.get("params") or {}).get("name") or "")
                raw_args = req_obj.get("arguments") or req_obj.get("args") or (req_obj.get("params") or {}).get("arguments") or raw_args
            if isinstance(raw_args, str):
                raw_args = json.loads(raw_args)
            logger.info("Relay call tool=%s msg_id=%s", tool_name, msg_id)
            output = await invoke_tool(tool_name, dict(raw_args or {}))

        encoded = json.dumps(output).encode("utf-8")
        if len(encoded) > 64000 and isinstance(output, dict) and isinstance(output.get("summary"), str):
            output = {**output, "summary": output["summary"][:1500]}
        reply_coro = client.call_tool(
            "endpoint_reply", {"message_id": msg_id, "output": output}, timeout_seconds=18.0
        )
        if fast_overlap:
            reply_res, ack_res = await asyncio.gather(reply_coro, ack_task, return_exceptions=True)
            if isinstance(ack_res, Exception):
                logger.debug("Relay ack note for %s: %r", msg_id, ack_res)
            if isinstance(reply_res, Exception):
                raise reply_res
        else:
            await reply_coro
        elapsed_ms = round((time.perf_counter() - t_start) * 1000.0, 1)
        print(f"[relay] reply msg_id={msg_id} ({elapsed_ms} ms) output={output}", flush=True)
    except DeliveryBoundaryError as exc:
        if not ack_task.done():
            ack_task.cancel()
        logger.warning("Relay item %s failed at delivery boundary: %s", msg_id, exc)
        try:
            await client.call_tool(
                "endpoint_reply",
                {
                    "message_id": msg_id,
                    "error": {
                        "code": exc.record.get("failure_category") or "delivery_error",
                        "message": str(exc.record.get("validation_error") or exc)[:500],
                        "data": exc.record,
                    },
                },
                timeout_seconds=10.0,
            )
        except Exception:
            pass
    except Exception as exc:
        if not ack_task.done():
            ack_task.cancel()
        logger.exception("Relay item %s failed", msg_id)
        try:
            await client.call_tool(
                "endpoint_reply",
                {"message_id": msg_id, "error": {"code": "handler_error", "message": str(exc)[:500]}},
                timeout_seconds=10.0,
            )
        except Exception:
            pass


async def run_relay_loop(
    *,
    relay_url: str,
    relay_key: str,
    invoke_tool: ToolInvoker,
    invoke_webhook: WebhookInvoker,
    harness_version: str,
    stop_event: asyncio.Event,
) -> None:
    """Long-poll Sim Hours Relay inbox until stop_event is set."""
    client = RelayClient(relay_url, relay_key)
    in_flight: set[asyncio.Task[None]] = set()
    try:
        while not stop_event.is_set():
            try:
                res = await client.call_tool("endpoint_inbox_next", {"wait_s": 8}, timeout_seconds=25.0)
                item = res.get("item") if isinstance(res, dict) else None
                if isinstance(item, dict):
                    t = asyncio.create_task(
                        handle_relay_item(
                            client=client,
                            item=item,
                            invoke_tool=invoke_tool,
                            invoke_webhook=invoke_webhook,
                            harness_version=harness_version,
                        )
                    )
                    in_flight.add(t)
                    t.add_done_callback(in_flight.discard)
                    continue
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Relay poll error (%s): %r", type(exc).__name__, exc)
                await client.aclose_poll()
                err_str = repr(exc)
                await asyncio.sleep(10.0 if any(c in err_str for c in ("401", "403", "502", "503")) else 2.0)
    finally:
        for t in list(in_flight):
            t.cancel()
        await client.aclose()
