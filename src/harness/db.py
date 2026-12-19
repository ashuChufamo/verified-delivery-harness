"""SQLite transactional persistence for orders, deliveries, idempotency, releases, and ledger."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    product_id TEXT NOT NULL,
    client_name TEXT NOT NULL,
    request_text TEXT NOT NULL,
    world_json TEXT NOT NULL,
    virtual_now TEXT NOT NULL,
    model_gateway_json TEXT,
    state TEXT NOT NULL,
    stage TEXT NOT NULL,
    note TEXT NOT NULL,
    release_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deliveries (
    request_id TEXT PRIMARY KEY,
    product_id TEXT NOT NULL,
    run_id TEXT,
    kind TEXT NOT NULL,
    virtual_now TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL,
    served_by_version TEXT NOT NULL,
    summary TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS business_idempotency (
    idempotency_key TEXT PRIMARY KEY,
    product_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    request_id TEXT,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS releases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    version TEXT NOT NULL,
    commit_sha TEXT NOT NULL,
    repo_url TEXT NOT NULL,
    image_digest TEXT,
    is_live INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(product_id, version)
);

CREATE TABLE IF NOT EXISTS ticket_policies (
    product_id TEXT NOT NULL,
    ticket_id TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    opened_virtual_now TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (product_id, ticket_id)
);

CREATE TABLE IF NOT EXISTS ledger_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    product_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    harness TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    duration_ms REAL NOT NULL DEFAULT 0.0,
    outcome TEXT NOT NULL,
    commit_sha TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_budgets (
    run_id TEXT PRIMARY KEY,
    budget_usd REAL NOT NULL,
    spent_usd REAL NOT NULL DEFAULT 0.0,
    killed INTEGER NOT NULL DEFAULT 0,
    kill_reason TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS webhook_receipts (
    webhook_id TEXT PRIMARY KEY,
    status_code INTEGER NOT NULL,
    content_type TEXT NOT NULL,
    body_text TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS delivery_failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT,
    request_id TEXT NOT NULL,
    product_id TEXT NOT NULL,
    ticket_id TEXT,
    served_by_version TEXT NOT NULL,
    tool_name TEXT,
    failure_category TEXT NOT NULL,
    validation_error TEXT NOT NULL,
    retry_count INTEGER NOT NULL DEFAULT 0,
    elapsed_ms REAL NOT NULL DEFAULT 0.0,
    disposition TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class HarnessDB:
    """Thread-safe transactional SQLite repository."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(SCHEMA_SQL)
            finally:
                conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Acquire RLock + SQLite IMMEDIATE transaction for atomic read-modify-write."""
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    @contextmanager
    def readonly(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._connect()
            try:
                yield conn
            finally:
                conn.close()

    # --- Orders (transport idempotency on order_id) ---

    def create_or_get_order(
        self,
        *,
        order_id: str,
        run_id: str,
        kind: str,
        product_id: str,
        client_name: str,
        request_text: str,
        world: dict[str, Any],
        virtual_now: str,
        model_gateway: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], bool]:
        """Insert order if new for run_id; supersede stale prior-run rows when order_id repeats across runs."""
        now = utc_now_iso()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()
            if existing is not None:
                if str(existing["run_id"]) == str(run_id):
                    return self._decode_order(existing), False
                if kind == "new_product":
                    conn.execute("DELETE FROM orders WHERE order_id = ? OR (product_id = ? AND run_id != ?)", (order_id, product_id, run_id))
                    conn.execute("DELETE FROM releases WHERE product_id = ? AND run_id != ?", (product_id, run_id))
                    conn.execute("DELETE FROM deliveries WHERE product_id = ? AND run_id != ?", (product_id, run_id))
                    conn.execute("DELETE FROM business_idempotency WHERE product_id = ?", (product_id,))
                    conn.execute("DELETE FROM ticket_policies WHERE product_id = ?", (product_id,))
                else:
                    conn.execute("DELETE FROM orders WHERE order_id = ?", (order_id,))

            conn.execute(
                """
                INSERT INTO orders (
                    order_id, run_id, kind, product_id, client_name, request_text,
                    world_json, virtual_now, model_gateway_json, state, stage, note,
                    release_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order_id,
                    run_id,
                    kind,
                    product_id,
                    client_name,
                    request_text,
                    json.dumps(world),
                    virtual_now,
                    json.dumps(model_gateway) if model_gateway is not None else None,
                    "queued",
                    "queued",
                    "Order accepted",
                    None,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()
            return self._decode_order(row), True

    def update_order_status(
        self,
        order_id: str,
        *,
        state: str,
        stage: str,
        note: str,
        release: dict[str, Any] | None = None,
    ) -> None:
        now = utc_now_iso()
        with self.transaction() as conn:
            if release is not None:
                conn.execute(
                    """
                    UPDATE orders
                    SET state = ?, stage = ?, note = ?, release_json = ?, updated_at = ?
                    WHERE order_id = ?
                    """,
                    (state, stage, note, json.dumps(release), now, order_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE orders
                    SET state = ?, stage = ?, note = ?, updated_at = ?
                    WHERE order_id = ?
                    """,
                    (state, stage, note, now, order_id),
                )

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT * FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()
            return self._decode_order(row) if row is not None else None

    @staticmethod
    def _decode_order(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "order_id": row["order_id"],
            "run_id": row["run_id"],
            "kind": row["kind"],
            "product_id": row["product_id"],
            "client_name": row["client_name"],
            "request_text": row["request_text"],
            "world": json.loads(row["world_json"]),
            "virtual_now": row["virtual_now"],
            "model_gateway": (
                json.loads(row["model_gateway_json"])
                if row["model_gateway_json"]
                else None
            ),
            "state": row["state"],
            "stage": row["stage"],
            "note": row["note"],
            "release": json.loads(row["release_json"]) if row["release_json"] else None,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    # --- Deliveries (transport idempotency on request_id) ---

    def get_delivery(self, request_id: str) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT * FROM deliveries WHERE request_id = ?", (request_id,)
            ).fetchone()
            if row is None:
                return None
            return json.loads(row["result_json"])

    def record_delivery_if_absent(
        self,
        *,
        request_id: str,
        product_id: str,
        run_id: str | None,
        kind: str,
        virtual_now: str,
        payload: dict[str, Any],
        status: str,
        served_by_version: str,
        summary: str,
    ) -> tuple[dict[str, Any], bool]:
        """Atomically record delivery result; returns (result_dict, inserted)."""
        now = utc_now_iso()
        result = {
            "request_id": request_id,
            "status": status,
            "served_by_version": served_by_version,
            "summary": summary,
        }
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT result_json FROM deliveries WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if existing is not None:
                return json.loads(existing["result_json"]), False

            conn.execute(
                """
                INSERT INTO deliveries (
                    request_id, product_id, run_id, kind, virtual_now, payload_json,
                    status, served_by_version, summary, result_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    request_id,
                    product_id,
                    run_id,
                    kind,
                    virtual_now,
                    json.dumps(payload),
                    status,
                    served_by_version,
                    summary,
                    json.dumps(result),
                    now,
                ),
            )
            return result, True

    def list_deliveries(self, product_id: str | None = None) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            if product_id:
                rows = conn.execute(
                    "SELECT * FROM deliveries WHERE product_id = ? ORDER BY created_at ASC",
                    (product_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM deliveries ORDER BY created_at ASC"
                ).fetchall()
            return [dict(r) for r in rows]

    # --- Business Idempotency (separate from transport request_id) ---

    def claim_business_operation(
        self,
        *,
        idempotency_key: str,
        product_id: str,
        operation: str,
        request_id: str | None,
        response: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        """Atomically claim a business side-effect key. Returns (stored_response, claimed_new)."""
        now = utc_now_iso()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT response_json FROM business_idempotency WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                return json.loads(existing["response_json"]), False

            conn.execute(
                """
                INSERT INTO business_idempotency (
                    idempotency_key, product_id, operation, request_id, response_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    idempotency_key,
                    product_id,
                    operation,
                    request_id,
                    json.dumps(response),
                    now,
                ),
            )
            return response, True

    def release_business_operation(self, idempotency_key: str) -> None:
        """Remove a business claim so a failed side-effect can be retried safely."""
        with self.transaction() as conn:
            conn.execute(
                "DELETE FROM business_idempotency WHERE idempotency_key = ?",
                (idempotency_key,),
            )

    def get_business_operation(self, idempotency_key: str) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT response_json FROM business_idempotency WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            return json.loads(row["response_json"]) if row is not None else None

    # --- Releases & Ticket Policy Pinning ---

    def record_release(
        self,
        *,
        product_id: str,
        run_id: str,
        order_id: str,
        version: str,
        commit_sha: str,
        repo_url: str,
        image_digest: str | None = None,
        make_live: bool = False,
        notes: str = "",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self.transaction() as conn:
            if make_live:
                conn.execute(
                    "UPDATE releases SET is_live = 0 WHERE product_id = ?",
                    (product_id,),
                )
            conn.execute(
                """
                INSERT INTO releases (
                    product_id, run_id, order_id, version, commit_sha, repo_url,
                    image_digest, is_live, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(product_id, version) DO UPDATE SET
                    commit_sha = excluded.commit_sha,
                    repo_url = excluded.repo_url,
                    image_digest = excluded.image_digest,
                    is_live = excluded.is_live,
                    notes = excluded.notes
                """,
                (
                    product_id,
                    run_id,
                    order_id,
                    version,
                    commit_sha,
                    repo_url,
                    image_digest,
                    1 if make_live else 0,
                    notes,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM releases WHERE product_id = ? AND version = ?",
                (product_id, version),
            ).fetchone()
            return dict(row)

    def set_live_release(self, product_id: str, version: str) -> None:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT version FROM releases WHERE product_id = ? AND version = ?",
                (product_id, version),
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown release {product_id}@{version}")
            conn.execute(
                "UPDATE releases SET is_live = 0 WHERE product_id = ?", (product_id,)
            )
            conn.execute(
                "UPDATE releases SET is_live = 1 WHERE product_id = ? AND version = ?",
                (product_id, version),
            )

    def get_live_release(self, product_id: str) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT * FROM releases WHERE product_id = ? AND is_live = 1",
                (product_id,),
            ).fetchone()
            return dict(row) if row is not None else None

    def list_releases(self, product_id: str | None = None) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            if product_id:
                rows = conn.execute(
                    "SELECT * FROM releases WHERE product_id = ? ORDER BY id ASC",
                    (product_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM releases ORDER BY id ASC").fetchall()
            return [dict(r) for r in rows]

    def pin_or_get_ticket_policy(
        self,
        *,
        product_id: str,
        ticket_id: str,
        current_policy_version: str,
        opened_virtual_now: str,
    ) -> str:
        """Pin ticket to the policy version active when first seen; preserve across upgrades."""
        now = utc_now_iso()
        with self.transaction() as conn:
            row = conn.execute(
                """
                SELECT policy_version FROM ticket_policies
                WHERE product_id = ? AND ticket_id = ?
                """,
                (product_id, ticket_id),
            ).fetchone()
            if row is not None:
                return row["policy_version"]
            conn.execute(
                """
                INSERT INTO ticket_policies (
                    product_id, ticket_id, policy_version, opened_virtual_now, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    product_id,
                    ticket_id,
                    current_policy_version,
                    opened_virtual_now,
                    now,
                ),
            )
            return current_policy_version

    # --- Ledger & Budget ---

    def insert_ledger_entry(
        self,
        *,
        run_id: str,
        order_id: str,
        product_id: str,
        stage: str,
        harness: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cached_tokens: int,
        cost_usd: float,
        duration_ms: float,
        outcome: str,
        commit_sha: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        now = utc_now_iso()
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO ledger_entries (
                    run_id, order_id, product_id, stage, harness, model,
                    prompt_tokens, completion_tokens, cached_tokens, cost_usd,
                    duration_ms, outcome, commit_sha, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    order_id,
                    product_id,
                    stage,
                    harness,
                    model,
                    prompt_tokens,
                    completion_tokens,
                    cached_tokens,
                    cost_usd,
                    duration_ms,
                    outcome,
                    commit_sha,
                    json.dumps(metadata or {}),
                    now,
                ),
            )
            return int(cur.lastrowid)

    def list_ledger_entries(self, run_id: str | None = None) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            if run_id:
                rows = conn.execute(
                    "SELECT * FROM ledger_entries WHERE run_id = ? ORDER BY id ASC",
                    (run_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM ledger_entries ORDER BY id ASC"
                ).fetchall()
            return [dict(r) for r in rows]

    def init_run_budget(self, run_id: str, budget_usd: float) -> dict[str, Any]:
        now = utc_now_iso()
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM run_budgets WHERE run_id = ?", (run_id,)
            ).fetchone()
            if row is not None:
                return dict(row)
            conn.execute(
                """
                INSERT INTO run_budgets (run_id, budget_usd, spent_usd, killed, kill_reason, updated_at)
                VALUES (?, ?, 0.0, 0, '', ?)
                """,
                (run_id, budget_usd, now),
            )
            row = conn.execute(
                "SELECT * FROM run_budgets WHERE run_id = ?", (run_id,)
            ).fetchone()
            return dict(row)

    def add_spend_and_check(
        self, run_id: str, delta_usd: float, default_budget_usd: float
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM run_budgets WHERE run_id = ?", (run_id,)
            ).fetchone()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO run_budgets (run_id, budget_usd, spent_usd, killed, kill_reason, updated_at)
                    VALUES (?, ?, 0.0, 0, '', ?)
                    """,
                    (run_id, default_budget_usd, now),
                )
                row = conn.execute(
                    "SELECT * FROM run_budgets WHERE run_id = ?", (run_id,)
                ).fetchone()

            new_spent = float(row["spent_usd"]) + float(delta_usd)
            killed = int(row["killed"])
            reason = row["kill_reason"]
            if new_spent > float(row["budget_usd"]) and not killed:
                killed = 1
                reason = f"Budget exceeded: ${new_spent:.4f} > ${float(row['budget_usd']):.4f}"

            conn.execute(
                """
                UPDATE run_budgets
                SET spent_usd = ?, killed = ?, kill_reason = ?, updated_at = ?
                WHERE run_id = ?
                """,
                (new_spent, killed, reason, now, run_id),
            )
            updated = conn.execute(
                "SELECT * FROM run_budgets WHERE run_id = ?", (run_id,)
            ).fetchone()
            return dict(updated)

    def kill_run(self, run_id: str, reason: str) -> None:
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO run_budgets (run_id, budget_usd, spent_usd, killed, kill_reason, updated_at)
                VALUES (?, 0.0, 0.0, 1, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    killed = 1,
                    kill_reason = excluded.kill_reason,
                    updated_at = excluded.updated_at
                """,
                (run_id, reason, now),
            )

    def get_run_budget(self, run_id: str) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT * FROM run_budgets WHERE run_id = ?", (run_id,)
            ).fetchone()
            return dict(row) if row is not None else None

    def get_webhook_receipt(self, webhook_id: str) -> dict[str, Any] | None:
        with self.readonly() as conn:
            row = conn.execute(
                "SELECT * FROM webhook_receipts WHERE webhook_id = ?", (webhook_id,)
            ).fetchone()
            return dict(row) if row is not None else None

    def record_webhook_receipt(
        self, *, webhook_id: str, status_code: int, content_type: str, body_text: str
    ) -> None:
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO webhook_receipts (
                    webhook_id, status_code, content_type, body_text, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (webhook_id, status_code, content_type, body_text, now),
            )

    def record_delivery_failure(
        self,
        *,
        run_id: str | None,
        request_id: str,
        product_id: str,
        ticket_id: str | None,
        served_by_version: str,
        tool_name: str | None,
        failure_category: str,
        validation_error: str,
        retry_count: int,
        elapsed_ms: float,
        disposition: str,
    ) -> dict[str, Any]:
        """Persist observable delivery failure telemetry without poisoning `deliveries` idempotency."""
        now = utc_now_iso()
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO delivery_failures (
                    run_id, request_id, product_id, ticket_id, served_by_version,
                    tool_name, failure_category, validation_error, retry_count,
                    elapsed_ms, disposition, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    request_id,
                    product_id,
                    ticket_id,
                    served_by_version,
                    tool_name,
                    failure_category,
                    validation_error,
                    retry_count,
                    elapsed_ms,
                    disposition,
                    now,
                ),
            )
            row_id = int(cur.lastrowid)
        return {
            "id": row_id,
            "run_id": run_id,
            "request_id": request_id,
            "product_id": product_id,
            "ticket_id": ticket_id,
            "served_by_version": served_by_version,
            "tool_name": tool_name,
            "failure_category": failure_category,
            "validation_error": validation_error,
            "retry_count": retry_count,
            "elapsed_ms": elapsed_ms,
            "disposition": disposition,
            "created_at": now,
        }

    def list_delivery_failures(self, request_id: str | None = None) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            if request_id:
                rows = conn.execute(
                    "SELECT * FROM delivery_failures WHERE request_id = ? ORDER BY id ASC",
                    (request_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM delivery_failures ORDER BY id ASC").fetchall()
            return [dict(r) for r in rows]

    def list_orders(self, product_id: str | None = None) -> list[dict[str, Any]]:
        with self.readonly() as conn:
            if product_id:
                rows = conn.execute(
                    "SELECT * FROM orders WHERE product_id = ? ORDER BY updated_at DESC",
                    (product_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM orders ORDER BY updated_at DESC").fetchall()
            return [self._decode_order(r) for r in rows]
