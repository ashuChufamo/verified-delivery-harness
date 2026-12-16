"""Blue-green product runtime manager and zero-downtime traffic dispatcher."""
from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from harness.db import HarnessDB, utc_now_iso

DeliveryHandler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass
class DeploymentSlot:
    product_id: str
    version: str
    commit_sha: str
    repo_url: str
    mold: dict[str, Any]
    handler: DeliveryHandler
    healthy: bool = False
    in_flight: int = 0


@dataclass
class ProductRouterState:
    product_id: str
    active_version: str | None = None
    slots: dict[str, DeploymentSlot] = field(default_factory=dict)


class BlueGreenRuntimeManager:
    """Hosts multiple immutable product versions side-by-side and swaps traffic atomically."""

    def __init__(self, db: HarnessDB, deliveries_dir: Path) -> None:
        self.db = db
        self.deliveries_dir = deliveries_dir
        self.deliveries_dir.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()
        self._file_lock = threading.Lock()
        self._products: dict[str, ProductRouterState] = {}

    async def deploy_candidate(
        self,
        *,
        product_id: str,
        version: str,
        commit_sha: str,
        repo_url: str,
        mold: dict[str, Any],
        handler: DeliveryHandler,
        health_check_fn: Callable[[], Awaitable[bool]] | None = None,
    ) -> DeploymentSlot:
        """Start candidate version beside live version, health-check it, then atomically cut over.

        If health_check_fn returns False or raises, the previous live version remains untouched.
        """
        slot = DeploymentSlot(
            product_id=product_id,
            version=version,
            commit_sha=commit_sha,
            repo_url=repo_url,
            mold=mold,
            handler=handler,
            healthy=False,
        )

        # Health-check BEFORE touching live traffic pointer (Blue stays live!)
        is_healthy = True if health_check_fn is None else await health_check_fn()
        if not is_healthy:
            raise RuntimeError(f"Candidate {product_id}@{version} failed pre-switch health check; kept previous version live")
        slot.healthy = True

        async with self._lock:
            state = self._products.setdefault(product_id, ProductRouterState(product_id=product_id))
            state.slots[version] = slot
            state.active_version = version

        return slot

    def rehydrate_slot(
        self,
        *,
        product_id: str,
        version: str,
        commit_sha: str,
        repo_url: str,
        mold: dict[str, Any],
        handler: DeliveryHandler,
        is_live: bool,
    ) -> None:
        """Re-register an existing persisted release into memory after a server/container restart."""
        slot = DeploymentSlot(
            product_id=product_id,
            version=version,
            commit_sha=commit_sha,
            repo_url=repo_url,
            mold=mold,
            handler=handler,
            healthy=True,
        )
        state = self._products.setdefault(product_id, ProductRouterState(product_id=product_id))
        state.slots[version] = slot
        if is_live or state.active_version is None:
            state.active_version = version

    def get_active_version(self, product_id: str) -> str | None:
        state = self._products.get(product_id)
        if state and state.active_version:
            return state.active_version
        live = self.db.get_live_release(product_id)
        return live["version"] if live else None

    async def dispatch_delivery(
        self,
        *,
        product_id: str,
        request_id: str,
        kind: str,
        virtual_now: str,
        payload: dict[str, Any],
        run_id: str | None = None,
        timeout_seconds: float = 55.0,
    ) -> dict[str, Any]:
        """Route delivery with transport idempotency, pinned ticket policy, and version attribution."""
        # 1. Transport idempotency check (same request_id twice returns exact first result)
        cached = self.db.get_delivery(request_id)
        if cached is not None:
            return cached

        # 2. Pick target slot atomically
        async with self._lock:
            state = self._products.get(product_id)
            if state is None or state.active_version is None:
                # Fallback if server restarted after release record existed
                live = self.db.get_live_release(product_id)
                if live is None:
                    result, _ = self.db.record_delivery_if_absent(
                        request_id=request_id,
                        product_id=product_id,
                        run_id=run_id,
                        kind=kind,
                        virtual_now=virtual_now,
                        payload=payload,
                        status="rejected",
                        served_by_version="unreleased",
                        summary=f"No live deployment found for product {product_id}",
                    )
                    self._append_delivery_log(run_id, product_id, result, virtual_now)
                    return result
                version = live["version"]
                slot = None
            else:
                version = state.active_version
                # If ticket was opened under an earlier version and that slot is still hosted,
                # preserve original ticket policy version across upgrades!
                ticket_id = str(payload.get("ticket_id") or payload.get("id") or "")
                if not ticket_id and payload.get("approval_id"):
                    pending = self.db.get_business_operation(
                        f"pending_approval:{product_id}:{payload['approval_id']}"
                    )
                    if isinstance(pending, dict) and pending.get("ticket_id"):
                        ticket_id = str(pending["ticket_id"])
                if not ticket_id and payload.get("subject"):
                    subj = str(payload["subject"]).strip()
                    if subj:
                        ticket_id = subj
                if ticket_id:
                    pinned = self.db.pin_or_get_ticket_policy(
                        product_id=product_id,
                        ticket_id=ticket_id,
                        current_policy_version=version,
                        opened_virtual_now=virtual_now,
                    )
                    if pinned in state.slots:
                        version = pinned
                slot = state.slots[version]
                slot.in_flight += 1

        # 3. Execute handler outside global lock so blue/green switches never block or drop traffic
        try:
            if slot is None:
                outcome = {
                    "status": "deferred",
                    "summary": f"Product {product_id}@{version} accepted {kind} for offline/post-restart replay",
                }
            else:
                outcome = await asyncio.wait_for(
                    slot.handler(
                        {
                            "product_id": product_id,
                            "request_id": request_id,
                            "kind": kind,
                            "virtual_now": virtual_now,
                            "payload": payload,
                            "version": version,
                            "mold": slot.mold,
                        }
                    ),
                    timeout=timeout_seconds,
                )
        finally:
            if slot is not None:
                async with self._lock:
                    slot.in_flight = max(0, slot.in_flight - 1)

        status = str(outcome.get("status", "handled"))
        if status not in {"handled", "deferred", "rejected"}:
            status = "handled"
        summary = str(outcome.get("summary", f"{kind} processed by {version}"))

        # 4. Atomic record (guards concurrent identical request_id races)
        result, inserted = self.db.record_delivery_if_absent(
            request_id=request_id,
            product_id=product_id,
            run_id=run_id,
            kind=kind,
            virtual_now=virtual_now,
            payload=payload,
            status=status,
            served_by_version=version,
            summary=summary,
        )
        if inserted:
            self._append_delivery_log(run_id, product_id, result, virtual_now)
        return result

    def _append_delivery_log(
        self,
        run_id: str | None,
        product_id: str,
        result: dict[str, Any],
        virtual_now: str,
    ) -> None:
        fname = f"{run_id or 'default'}.jsonl"
        target = self.deliveries_dir / fname
        record = {
            "timestamp": utc_now_iso(),
            "run_id": run_id,
            "product_id": product_id,
            "request_id": result["request_id"],
            "status": result["status"],
            "served_by_version": result["served_by_version"],
            "virtual_now": virtual_now,
            "summary": result["summary"],
        }
        with self._file_lock:
            with target.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
