from __future__ import annotations
import hashlib
import hmac
import json
import threading
import time
import uuid
from decimal import Decimal
from .models import Cart, InvalidTransition, Order, OrderStatus
from .payments import FakePaymentProvider
from .pricing import PriceBreakdown, price_cart

class IdempotencyConflict(Exception):
    """Same idempotency key reused with a different request payload."""

class WebhookError(Exception):
    """Bad signature, stale timestamp, or malformed webhook."""

class CheckoutService:
    """Cart -> order -> payment -> webhook confirmation.

    Two idempotency layers, because checkouts retry at two points:
    1. Checkout requests carry an idempotency key. Replaying the same key
       with the same cart returns the original order instead of creating a
       second one (and a second charge). The same key with a different cart
       is a conflict, not a silent overwrite.
    2. Webhooks carry event ids. Providers deliver at-least-once, so a
       duplicate event is acknowledged and ignored, never applied twice.
    """

    def __init__(self, provider: FakePaymentProvider, webhook_secret: str,
                 tax_rate: Decimal = Decimal("0.13"),
                 signature_tolerance_seconds: int = 300):
        self.provider = provider
        self._secret = webhook_secret
        self._tax_rate = tax_rate
        self._tolerance = signature_tolerance_seconds
        self._lock = threading.RLock()
        self._orders: dict[str, Order] = {}
        self._idempotency: dict[str, tuple[str, str]] = {}  # key -> (fingerprint, order_id)
        self._processed_events: set[str] = set()

    @staticmethod
    def _fingerprint(cart: Cart, promo_code: str | None, card_token: str) -> str:
        payload = json.dumps(
            {"items": sorted([i.sku, str(i.unit_price), i.quantity] for i in cart.items),
             "promo": promo_code, "card": card_token},
            sort_keys=True).encode()
        return hashlib.sha256(payload).hexdigest()

    def checkout(self, cart: Cart, idempotency_key: str,
                 promo_code: str | None = None,
                 card_token: str = "tok_fake_ok") -> tuple[Order, PriceBreakdown, bool]:
        """Returns (order, price breakdown, replayed). `replayed` is True when
        the idempotency key matched an earlier identical request."""
        if not cart.items:
            raise ValueError("cannot check out an empty cart")
        if not idempotency_key:
            raise ValueError("idempotency_key is required")
        fingerprint = self._fingerprint(cart, promo_code, card_token)
        with self._lock:
            seen = self._idempotency.get(idempotency_key)
            if seen is not None:
                seen_fingerprint, order_id = seen
                if seen_fingerprint != fingerprint:
                    raise IdempotencyConflict(
                        "idempotency key was already used with a different cart")
                order = self._orders[order_id]
                return order, price_cart(Cart(order.items), self._tax_rate, promo_code), True
            breakdown = price_cart(cart, self._tax_rate, promo_code)
            order = Order(id=f"ord_{uuid.uuid4().hex[:12]}", items=list(cart.items),
                          total=breakdown.total)
            payment = self.provider.create_payment(order.id, breakdown.total, "CAD", card_token)
            order.payment_id = payment["id"]
            # The order stays pending_payment until the webhook confirms;
            # a declined card is recorded by the payment_failed webhook.
            self._orders[order.id] = order
            self._idempotency[idempotency_key] = (fingerprint, order.id)
            return order, breakdown, False

    def get_order(self, order_id: str) -> Order:
        try:
            return self._orders[order_id]
        except KeyError:
            raise KeyError(f"unknown order {order_id!r}") from None

    def list_orders(self, *, status: str | None = None, limit: int = 50,
                    offset: int = 0) -> dict:
        if limit < 1 or offset < 0:
            raise ValueError("limit must be positive and offset non-negative")
        with self._lock:
            orders = list(self._orders.values())
            if status is not None:
                orders = [o for o in orders if o.status.value == status]
            page = orders[offset:offset + limit]
            return {"items": page, "total": len(orders),
                    "limit": limit, "offset": offset}

    def cancel_order(self, order_id: str) -> Order:
        with self._lock:
            order = self.get_order(order_id)
            order.transition(OrderStatus.CANCELLED)
            return order

    def fulfill_order(self, order_id: str) -> Order:
        with self._lock:
            order = self.get_order(order_id)
            order.transition(OrderStatus.FULFILLED)
            return order

    def refund_order(self, order_id: str) -> dict:
        with self._lock:
            order = self.get_order(order_id)
            order.transition(OrderStatus.REFUNDED)
            refund = self.provider.create_refund(order.payment_id or "", order.total)
            return {"order_id": order.id, "status": order.status.value,
                    "refund": refund}

    def verify_signature(self, body: bytes, signature_header: str,
                         now: int | None = None) -> None:
        parts = dict(p.split("=", 1) for p in signature_header.split(",") if "=" in p)
        timestamp, signature = parts.get("t"), parts.get("v1")
        if not timestamp or not signature:
            raise WebhookError("malformed signature header")
        try:
            ts = int(timestamp)
        except ValueError as exc:
            raise WebhookError("malformed signature timestamp") from exc
        current = int(time.time()) if now is None else now
        if abs(current - ts) > self._tolerance:
            raise WebhookError("webhook timestamp outside tolerance (possible replay)")
        signed = f"{ts}.".encode() + body
        expected = hmac.new(self._secret.encode(), signed, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise WebhookError("webhook signature verification failed")

    def handle_webhook(self, body: bytes, signature_header: str,
                       now: int | None = None) -> dict:
        """Verify, dedupe, and apply one webhook event. Returns a result dict;
        duplicates return {"duplicate": True} and change nothing."""
        self.verify_signature(body, signature_header, now=now)
        try:
            event = json.loads(body)
            event_id, event_type, data = event["id"], event["type"], event["data"]
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise WebhookError("malformed webhook body") from exc
        with self._lock:
            if event_id in self._processed_events:
                return {"event_id": event_id, "duplicate": True, "applied": False}
            order = self._orders.get(data.get("order_id", ""))
            if order is None:
                raise WebhookError(f"webhook for unknown order {data.get('order_id')!r}")
            applied = False
            try:
                if event_type == "payment.succeeded":
                    order.transition(OrderStatus.PAID)
                    applied = True
                elif event_type == "charge.refunded":
                    order.transition(OrderStatus.REFUNDED)
                    applied = True
                elif event_type == "payment.failed":
                    order.transition(OrderStatus.PAYMENT_FAILED)
                    applied = True
            except InvalidTransition:
                # e.g. a late success webhook for a cancelled order: record
                # the event as processed so retries stop, change nothing.
                applied = False
            self._processed_events.add(event_id)
            return {"event_id": event_id, "duplicate": False, "applied": applied,
                    "order_id": order.id, "order_status": order.status.value}
