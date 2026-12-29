"""Service layer: catalog-priced checkout with inventory reservation,
persisted orders/idempotency/webhook dedupe, and lifecycle operations.

Prices come from the catalog, never from the client: a checkout request
names SKUs and quantities, and the service prices them. That closes the
classic "edit the price in the request" hole by construction.
"""
from __future__ import annotations

import hashlib
import json
import os
from decimal import Decimal

from .checkout import CheckoutService, IdempotencyConflict, WebhookError
from .config import AppConfig
from .errors import ConflictError, NotFoundError, ValidationError
from .models import Cart, CartItem, InvalidTransition
from .observability import Metrics, get_logger, log_event
from .payments import FakePaymentProvider
from .pricing import price_cart
from .repository import CheckoutRepository

# Labelled test secret for the fake provider only. A real deployment sets
# CHECKOUT_WEBHOOK_SECRET in the environment; nothing real is signed here.
DEFAULT_TEST_SECRET = "test-only-fake-provider-secret"


def order_to_dict(order) -> dict:
    return {"id": order.id, "status": order.status.value,
            "total": str(order.total), "currency": order.currency,
            "payment_id": order.payment_id,
            "items": [{"sku": i.sku, "name": i.name,
                       "unit_price": str(i.unit_price), "quantity": i.quantity}
                      for i in order.items],
            "history": list(order.history)}


class StoreService:
    def __init__(self, config: AppConfig | None = None,
                 repository: CheckoutRepository | None = None,
                 webhook_secret: str | None = None) -> None:
        self.config = config or AppConfig()
        self.repo = repository or CheckoutRepository(self.config.db_path)
        secret = webhook_secret or os.environ.get(
            "CHECKOUT_WEBHOOK_SECRET", DEFAULT_TEST_SECRET)
        self.provider = FakePaymentProvider(secret)
        self.checkout_service = CheckoutService(self.provider, secret)
        self.metrics = Metrics()
        self.log = get_logger("ecommerce_checkout_service", self.config.log_level)

    # -- catalog --------------------------------------------------------------
    def add_product(self, sku: str, name: str, unit_price: str, stock: int) -> dict:
        try:
            return self.repo.upsert_product(sku, name, unit_price, stock)
        except Exception as exc:
            if isinstance(exc, ValidationError):
                raise
            raise ValidationError(f"invalid product: {exc}") from exc

    def list_products(self, **kwargs) -> dict:
        return self.repo.list_products(**kwargs)

    def _cart_from_lines(self, lines: list[dict]) -> Cart:
        if not lines:
            raise ValidationError("checkout needs at least one line item")
        cart = Cart()
        for line in lines:
            sku, qty = str(line.get("sku", "")), line.get("quantity", 1)
            if not isinstance(qty, int) or qty <= 0:
                raise ValidationError(f"quantity for {sku!r} must be a positive integer")
            product = self.repo.get_product(sku)  # NotFoundError if unknown
            cart.add(CartItem(sku, product["name"], product["unit_price"], qty))
        return cart

    def quote(self, lines: list[dict], promo_code: str | None = None) -> dict:
        cart = self._cart_from_lines(lines)
        try:
            breakdown = price_cart(cart, promo_code=promo_code)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        return {"subtotal": str(breakdown.subtotal),
                "discount": str(breakdown.discount),
                "shipping": str(breakdown.shipping), "tax": str(breakdown.tax),
                "total": str(breakdown.total), "currency": "CAD"}

    # -- checkout ---------------------------------------------------------------
    def checkout(self, lines: list[dict], idempotency_key: str,
                 promo_code: str | None = None,
                 card_token: str = "tok_fake_ok") -> dict:
        if not idempotency_key:
            raise ValidationError("idempotency_key is required")
        cart = self._cart_from_lines(lines)
        fingerprint = hashlib.sha256(json.dumps(
            {"lines": sorted((i.sku, i.quantity) for i in cart.items),
             "promo": promo_code}, sort_keys=True).encode()).hexdigest()
        seen = self.repo.idempotency_lookup(idempotency_key)
        if seen is not None:
            seen_fingerprint, order_id = seen
            if seen_fingerprint != fingerprint:
                raise ConflictError(
                    "idempotency key was already used with a different cart")
            self.metrics.inc("checkout_replays")
            return {**self.repo.get_order(order_id), "replayed": True}
        items = [{"sku": i.sku, "quantity": i.quantity} for i in cart.items]
        self.repo.reserve_stock(items)
        try:
            order, breakdown, _ = self.checkout_service.checkout(
                cart, idempotency_key=idempotency_key, promo_code=promo_code,
                card_token=card_token)
        except (ValueError, IdempotencyConflict) as exc:
            self.repo.release_stock(items)
            raise ValidationError(str(exc)) from exc
        self.repo.save_order(order_to_dict(order))
        self.repo.idempotency_store(idempotency_key, fingerprint, order.id)
        self.metrics.inc("checkouts")
        log_event(self.log, "checkout", order_id=order.id,
                  total=str(breakdown.total))
        return {**order_to_dict(order), "replayed": False,
                "breakdown": self.quote(lines, promo_code)}

    def handle_webhook(self, body: bytes, signature: str) -> dict:
        try:
            result = self.checkout_service.handle_webhook(body, signature)
        except WebhookError as exc:
            raise ValidationError(str(exc)) from exc
        if result.get("order_id"):
            order = self.checkout_service.get_order(result["order_id"])
            self.repo.save_order(order_to_dict(order))
            if order.status.value == "payment_failed":
                self.repo.release_stock(
                    [{"sku": i.sku, "quantity": i.quantity} for i in order.items])
        self.metrics.inc("webhooks_duplicate" if result.get("duplicate")
                         else "webhooks_applied")
        return result

    def simulate_payment_webhook(self, order_id: str, *, succeed: bool = True) -> dict:
        """Demo/test helper: build+deliver the fake provider's webhook."""
        order = self._live_order(order_id)
        payment = next((c for c in self.provider.charges
                        if c.get("order_id") == order.id), None)
        if payment is None:
            raise NotFoundError(f"no fake payment for order {order_id!r}")
        body, signature = self.provider.build_webhook(
            "payment.succeeded" if succeed else "payment.failed", payment)
        return self.handle_webhook(body, signature)

    # -- lifecycle ----------------------------------------------------------------
    def _live_order(self, order_id: str):
        try:
            return self.checkout_service.get_order(order_id)
        except KeyError:
            # Order persisted by an earlier process: surface it read-only.
            self.repo.get_order(order_id)
            raise ConflictError(
                f"order {order_id!r} is not live in this process; "
                "lifecycle changes need the owning process") from None

    def _transition(self, order_id: str, action: str) -> dict:
        order = self._live_order(order_id)
        try:
            if action == "cancel":
                result = order_to_dict(self.checkout_service.cancel_order(order_id))
                self.repo.release_stock(
                    [{"sku": i.sku, "quantity": i.quantity} for i in order.items])
            elif action == "fulfill":
                result = order_to_dict(self.checkout_service.fulfill_order(order_id))
            elif action == "refund":
                refund = self.checkout_service.refund_order(order_id)
                result = {**order_to_dict(order), "refund": refund["refund"]}
            else:
                raise ValidationError(f"unknown action {action!r}")
        except InvalidTransition as exc:
            raise ConflictError(str(exc)) from exc
        self.repo.save_order(order_to_dict(order))
        self.metrics.inc(f"orders_{action}ed" if action != "fulfill"
                         else "orders_fulfilled")
        return result

    def cancel(self, order_id: str) -> dict:
        return self._transition(order_id, "cancel")

    def fulfill(self, order_id: str) -> dict:
        return self._transition(order_id, "fulfill")

    def refund(self, order_id: str) -> dict:
        return self._transition(order_id, "refund")

    def get_order(self, order_id: str) -> dict:
        return self.repo.get_order(order_id)

    def list_orders(self, **kwargs) -> dict:
        return self.repo.list_orders(**kwargs)

    def seed(self) -> dict:
        """Synthetic sample catalog, labelled in every product name."""
        products = [
            ("sauce-001", "[synthetic] Jerk sauce 250ml", "12.00", 40),
            ("rub-001", "[synthetic] Spice rub 100g", "6.00", 60),
            ("gift-001", "[synthetic] Gift set", "45.00", 10),
            ("bulk-001", "[synthetic] Catering case", "120.00", 5),
        ]
        for sku, name, price, stock in products:
            self.add_product(sku, name, price, stock)
        return {"seeded_products": len(products), "synthetic": True}

    def health(self) -> dict:
        return {"status": "ok", "provider": self.provider.name, **self.repo.stats()}

    def metrics_snapshot(self) -> dict:
        return {**self.metrics.snapshot(), **self.repo.stats(),
                "fake_charges_created": len(self.provider.charges)}
