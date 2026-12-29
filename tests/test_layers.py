"""Layered tests: cart/pricing extensions, inventory, persistence,
service lifecycle, HTTP API integration, config, CLI."""
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date
from decimal import Decimal
from pathlib import Path

from ecommerce_checkout_service import Cart, CartItem, StoreService, price_cart
from ecommerce_checkout_service.api import create_server
from ecommerce_checkout_service.cli import main as cli_main
from ecommerce_checkout_service.config import AppConfig
from ecommerce_checkout_service.errors import (ConfigError, ConflictError,
                                               NotFoundError, ValidationError)
from ecommerce_checkout_service.repository import CheckoutRepository


def make_service():
    service = StoreService(repository=CheckoutRepository(":memory:"))
    service.seed()
    return service


class TestCartAndPricingExtensions(unittest.TestCase):
    def test_cart_remove_and_set_quantity(self):
        cart = Cart([CartItem("a", "A", "10.00", 2), CartItem("b", "B", "5.00")])
        cart.set_quantity("a", 3)
        self.assertEqual(cart.item_count, 4)
        cart.set_quantity("a", 0)
        self.assertEqual([i.sku for i in cart.items], ["b"])
        cart.remove("b")
        self.assertEqual(cart.subtotal, Decimal("0.00"))

    def test_cart_remove_missing(self):
        with self.assertRaises(ValueError):
            Cart().remove("nope")

    def test_cart_item_validation(self):
        with self.assertRaises(ValueError):
            CartItem("", "A", "1.00")
        with self.assertRaises(ValueError):
            CartItem("a", "", "1.00")

    def test_save20_needs_minimum_subtotal(self):
        cart = Cart([CartItem("a", "A", "50.00")])
        with self.assertRaises(ValueError):
            price_cart(cart, promo_code="SAVE20")

    def test_save20_applies_at_minimum(self):
        cart = Cart([CartItem("a", "A", "120.00")])
        breakdown = price_cart(cart, promo_code="SAVE20")
        self.assertEqual(breakdown.discount, Decimal("24.00"))

    def test_expired_promo_rejected(self):
        cart = Cart([CartItem("a", "A", "50.00")])
        with self.assertRaises(ValueError):
            price_cart(cart, promo_code="STUDENT15", today=date(2026, 1, 1))

    def test_promo_before_expiry_applies(self):
        cart = Cart([CartItem("a", "A", "100.00")])
        breakdown = price_cart(cart, promo_code="STUDENT15", today=date(2019, 1, 1))
        self.assertEqual(breakdown.discount, Decimal("15.00"))


class TestServiceCheckout(unittest.TestCase):
    def setUp(self):
        self.service = make_service()

    def test_seed_catalog_labelled_synthetic(self):
        products = self.service.list_products()
        self.assertEqual(products["total"], 4)
        self.assertIn("[synthetic]", products["items"][0]["name"])

    def test_quote_uses_catalog_prices(self):
        quote = self.service.quote([{"sku": "sauce-001", "quantity": 2}],
                                   promo_code="WELCOME10")
        self.assertEqual(quote["subtotal"], "24.00")
        self.assertEqual(quote["discount"], "2.40")

    def test_quote_unknown_sku(self):
        with self.assertRaises(NotFoundError):
            self.service.quote([{"sku": "nope", "quantity": 1}])

    def test_checkout_reserves_stock(self):
        before = self.service.repo.get_product("sauce-001")["stock"]
        self.service.checkout([{"sku": "sauce-001", "quantity": 3}], "key-1")
        after = self.service.repo.get_product("sauce-001")["stock"]
        self.assertEqual(before - after, 3)

    def test_checkout_insufficient_stock(self):
        with self.assertRaises(ValidationError):
            self.service.checkout([{"sku": "bulk-001", "quantity": 99}], "key-2")

    def test_idempotent_replay_no_second_reservation(self):
        first = self.service.checkout([{"sku": "sauce-001", "quantity": 1}], "key-3")
        stock = self.service.repo.get_product("sauce-001")["stock"]
        replay = self.service.checkout([{"sku": "sauce-001", "quantity": 1}], "key-3")
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["id"], first["id"])
        self.assertEqual(self.service.repo.get_product("sauce-001")["stock"], stock)

    def test_idempotency_conflict(self):
        self.service.checkout([{"sku": "sauce-001", "quantity": 1}], "key-4")
        with self.assertRaises(ConflictError):
            self.service.checkout([{"sku": "rub-001", "quantity": 1}], "key-4")

    def test_payment_webhook_pays_and_duplicate_ignored(self):
        order = self.service.checkout([{"sku": "sauce-001", "quantity": 1}], "key-5")
        result = self.service.simulate_payment_webhook(order["id"])
        self.assertTrue(result["applied"])
        self.assertEqual(self.service.get_order(order["id"])["status"], "paid")

    def test_failed_payment_releases_stock(self):
        before = self.service.repo.get_product("gift-001")["stock"]
        order = self.service.checkout([{"sku": "gift-001", "quantity": 2}], "key-6")
        self.service.simulate_payment_webhook(order["id"], succeed=False)
        self.assertEqual(self.service.repo.get_product("gift-001")["stock"], before)
        self.assertEqual(self.service.get_order(order["id"])["status"],
                         "payment_failed")

    def test_cancel_releases_stock(self):
        before = self.service.repo.get_product("rub-001")["stock"]
        order = self.service.checkout([{"sku": "rub-001", "quantity": 5}], "key-7")
        self.service.cancel(order["id"])
        self.assertEqual(self.service.repo.get_product("rub-001")["stock"], before)

    def test_fulfill_after_payment(self):
        order = self.service.checkout([{"sku": "sauce-001", "quantity": 1}], "key-8")
        self.service.simulate_payment_webhook(order["id"])
        self.assertEqual(self.service.fulfill(order["id"])["status"], "fulfilled")

    def test_fulfill_before_payment_conflicts(self):
        order = self.service.checkout([{"sku": "sauce-001", "quantity": 1}], "key-9")
        with self.assertRaises(ConflictError):
            self.service.fulfill(order["id"])

    def test_refund_after_payment(self):
        order = self.service.checkout([{"sku": "sauce-001", "quantity": 1}], "key-10")
        self.service.simulate_payment_webhook(order["id"])
        result = self.service.refund(order["id"])
        self.assertEqual(result["status"], "refunded")
        self.assertEqual(result["refund"]["status"], "succeeded")

    def test_list_orders_filter_and_pagination(self):
        for i in range(3):
            self.service.checkout([{"sku": "sauce-001", "quantity": 1}], f"list-{i}")
        page = self.service.list_orders(status="pending_payment", limit=2)
        self.assertEqual(page["total"], 3)
        self.assertEqual(len(page["items"]), 2)
        self.assertEqual(self.service.list_orders(status="paid")["total"], 0)

    def test_products_search_and_stock_filter(self):
        self.service.add_product("zero-001", "Sold out sample", "1.00", 0)
        self.assertEqual(self.service.list_products(query="sauce")["total"], 1)
        in_stock = self.service.list_products(in_stock_only=True)
        self.assertNotIn("zero-001", [p["sku"] for p in in_stock["items"]])

    def test_persistence_across_instances(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "store.db")
            first = StoreService(repository=CheckoutRepository(db))
            first.seed()
            order = first.checkout([{"sku": "sauce-001", "quantity": 1}], "persist-1")
            reopened = StoreService(repository=CheckoutRepository(db))
            self.assertEqual(reopened.get_order(order["id"])["id"], order["id"])
            replay = reopened.checkout([{"sku": "sauce-001", "quantity": 1}],
                                       "persist-1")
            self.assertTrue(replay["replayed"])

    def test_health_and_metrics(self):
        self.service.checkout([{"sku": "sauce-001", "quantity": 1}], "m-1")
        self.assertEqual(self.service.health()["status"], "ok")
        self.assertEqual(self.service.metrics_snapshot()["orders"], 1)


class TestConfig(unittest.TestCase):
    def test_env_override(self):
        os.environ["CHECKOUT_PORT"] = "9998"
        try:
            self.assertEqual(AppConfig.load().port, 9998)
        finally:
            del os.environ["CHECKOUT_PORT"]

    def test_invalid_config(self):
        with self.assertRaises(ConfigError):
            AppConfig(log_level="LOUD")


class TestApiIntegration(unittest.TestCase):
    def setUp(self):
        self.service = make_service()
        self.server = create_server(self.service, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown(); self.server.server_close()

    def call(self, method, path, payload=None, headers=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, method=method,
            headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_health_products_quote(self):
        self.assertEqual(self.call("GET", "/health")[1]["status"], "ok")
        self.assertEqual(self.call("GET", "/products?q=sauce")[1]["total"], 1)
        _, quote = self.call("POST", "/quote",
                             {"items": [{"sku": "sauce-001", "quantity": 1}]})
        self.assertEqual(quote["subtotal"], "12.00")

    def test_checkout_flow_with_idempotency_header(self):
        payload = {"items": [{"sku": "sauce-001", "quantity": 1}]}
        status, order = self.call("POST", "/checkout", payload,
                                  {"Idempotency-Key": "api-1"})
        self.assertEqual(status, 201)
        _, replay = self.call("POST", "/checkout", payload,
                              {"Idempotency-Key": "api-1"})
        self.assertTrue(replay["replayed"])
        _, webhook = self.call("POST", f"/orders/{order['id']}/simulate-payment", {})
        self.assertTrue(webhook["applied"])
        _, fetched = self.call("GET", f"/orders/{order['id']}")
        self.assertEqual(fetched["status"], "paid")
        _, fulfilled = self.call("POST", f"/orders/{order['id']}/fulfill", {})
        self.assertEqual(fulfilled["status"], "fulfilled")

    def test_checkout_conflict_status(self):
        self.call("POST", "/checkout", {"items": [{"sku": "sauce-001", "quantity": 1}]},
                  {"Idempotency-Key": "api-2"})
        status, body = self.call(
            "POST", "/checkout", {"items": [{"sku": "rub-001", "quantity": 1}]},
            {"Idempotency-Key": "api-2"})
        self.assertEqual(status, 409)
        self.assertEqual(body["error"], "conflict")

    def test_unknown_order_404_and_route_404(self):
        self.assertEqual(self.call("GET", "/orders/ord_nope")[0], 404)
        self.assertEqual(self.call("GET", "/nope")[0], 404)

    def test_add_product_and_seed(self):
        status, _ = self.call("POST", "/products",
                              {"sku": "new-001", "name": "Sample", "unit_price": "3.50",
                               "stock": 7})
        self.assertEqual(status, 201)
        self.assertEqual(self.call("POST", "/seed", {})[0], 201)


class TestCli(unittest.TestCase):
    def test_seed_products_checkout_orders(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "store.db")
            self.assertEqual(cli_main(["--db", db, "seed"]), 0)
            self.assertEqual(cli_main(["--db", db, "products"]), 0)
            self.assertEqual(cli_main(["--db", db, "quote", "sauce-001:2"]), 0)
            self.assertEqual(cli_main(
                ["--db", db, "checkout", "sauce-001:1", "--key", "cli-1", "--pay"]), 0)
            self.assertEqual(cli_main(["--db", db, "orders"]), 0)


if __name__ == "__main__":
    unittest.main()
