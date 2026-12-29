"""SQLite persistence: catalog/inventory, orders, idempotency keys,
processed webhook events.

The in-memory CheckoutService proved the flow; this layer is what makes
idempotency survive a restart, which is the whole point of an idempotency
key. Uniqueness is enforced by the schema (PRIMARY KEY on the key and on
the event id), not by hoping two processes agree.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from decimal import Decimal
from pathlib import Path

from .errors import NotFoundError, ValidationError


class CheckoutRepository:
    def __init__(self, db_path: str = ":memory:") -> None:
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS products (
                    sku TEXT PRIMARY KEY, name TEXT NOT NULL,
                    unit_price TEXT NOT NULL, stock INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS orders (
                    id TEXT PRIMARY KEY, status TEXT NOT NULL,
                    total TEXT NOT NULL, currency TEXT NOT NULL,
                    payment_id TEXT, items_json TEXT NOT NULL,
                    history_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                );
                CREATE TABLE IF NOT EXISTS idempotency_keys (
                    key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
                    order_id TEXT NOT NULL REFERENCES orders(id)
                );
                CREATE TABLE IF NOT EXISTS processed_events (
                    event_id TEXT PRIMARY KEY,
                    processed_at TEXT NOT NULL DEFAULT (datetime('now'))
                );
                """
            )

    # -- catalog / inventory -------------------------------------------------
    def upsert_product(self, sku: str, name: str, unit_price: str, stock: int) -> dict:
        if not sku.strip() or not name.strip() or stock < 0:
            raise ValidationError("sku/name required and stock cannot be negative")
        Decimal(unit_price)  # raises InvalidOperation on garbage
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO products(sku, name, unit_price, stock) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(sku) DO UPDATE SET name=excluded.name,"
                " unit_price=excluded.unit_price, stock=excluded.stock",
                (sku, name, str(Decimal(unit_price)), stock))
        return self.get_product(sku)

    def get_product(self, sku: str) -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM products WHERE sku = ?", (sku,)).fetchone()
        if row is None:
            raise NotFoundError(f"unknown sku {sku!r}")
        return dict(row)

    def list_products(self, *, query: str = "", limit: int = 50,
                      offset: int = 0, in_stock_only: bool = False) -> dict:
        if limit < 1 or offset < 0:
            raise ValidationError("limit must be positive and offset non-negative")
        where, params = "(sku LIKE ? OR name LIKE ?)", [f"%{query}%", f"%{query}%"]
        if in_stock_only:
            where += " AND stock > 0"
        with self._lock:
            total = self._conn.execute(
                f"SELECT COUNT(*) FROM products WHERE {where}", params).fetchone()[0]
            rows = self._conn.execute(
                f"SELECT * FROM products WHERE {where} ORDER BY sku LIMIT ? OFFSET ?",
                [*params, limit, offset]).fetchall()
        return {"items": [dict(r) for r in rows], "total": total,
                "limit": limit, "offset": offset}

    def reserve_stock(self, items: list[dict]) -> None:
        """Decrement stock for every line or none (single transaction)."""
        with self._lock, self._conn:
            for item in items:
                cur = self._conn.execute(
                    "UPDATE products SET stock = stock - ? WHERE sku = ? AND stock >= ?",
                    (item["quantity"], item["sku"], item["quantity"]))
                if cur.rowcount == 0:
                    raise ValidationError(
                        f"insufficient stock for sku {item['sku']!r}")

    def release_stock(self, items: list[dict]) -> None:
        with self._lock, self._conn:
            for item in items:
                self._conn.execute(
                    "UPDATE products SET stock = stock + ? WHERE sku = ?",
                    (item["quantity"], item["sku"]))

    # -- orders ---------------------------------------------------------------
    def save_order(self, order: dict) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO orders(id, status, total, currency, payment_id,"
                " items_json, history_json) VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET status=excluded.status,"
                " payment_id=excluded.payment_id, history_json=excluded.history_json",
                (order["id"], order["status"], order["total"], order["currency"],
                 order.get("payment_id"), json.dumps(order["items"]),
                 json.dumps(order["history"])))

    @staticmethod
    def _order_dict(row: sqlite3.Row) -> dict:
        data = dict(row)
        data["items"] = json.loads(data.pop("items_json"))
        data["history"] = json.loads(data.pop("history_json"))
        return data

    def get_order(self, order_id: str) -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"unknown order {order_id!r}")
        return self._order_dict(row)

    def list_orders(self, *, status: str | None = None, limit: int = 50,
                    offset: int = 0) -> dict:
        if limit < 1 or offset < 0:
            raise ValidationError("limit must be positive and offset non-negative")
        where, params = "1=1", []
        if status:
            where, params = "status = ?", [status]
        with self._lock:
            total = self._conn.execute(
                f"SELECT COUNT(*) FROM orders WHERE {where}", params).fetchone()[0]
            rows = self._conn.execute(
                f"SELECT * FROM orders WHERE {where} ORDER BY created_at, id"
                " LIMIT ? OFFSET ?", [*params, limit, offset]).fetchall()
        return {"items": [self._order_dict(r) for r in rows], "total": total,
                "limit": limit, "offset": offset}

    # -- idempotency / webhook dedupe -----------------------------------------
    def idempotency_lookup(self, key: str) -> tuple[str, str] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT fingerprint, order_id FROM idempotency_keys WHERE key = ?",
                (key,)).fetchone()
        return (row["fingerprint"], row["order_id"]) if row else None

    def idempotency_store(self, key: str, fingerprint: str, order_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO idempotency_keys(key, fingerprint, order_id)"
                " VALUES (?, ?, ?)", (key, fingerprint, order_id))

    def event_seen(self, event_id: str) -> bool:
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM processed_events WHERE event_id = ?",
                (event_id,)).fetchone() is not None

    def event_store(self, event_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO processed_events(event_id) VALUES (?)",
                (event_id,))

    def stats(self) -> dict:
        with self._lock:
            orders = self._conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
            products = self._conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
            revenue = self._conn.execute(
                "SELECT COALESCE(SUM(CAST(total AS REAL)), 0) FROM orders"
                " WHERE status IN ('paid', 'fulfilled')").fetchone()[0]
        return {"orders": orders, "products": products,
                "paid_revenue_cad": round(revenue, 2)}

    def close(self) -> None:
        with self._lock:
            self._conn.close()
