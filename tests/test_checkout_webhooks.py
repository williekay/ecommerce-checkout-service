import time
import unittest
from ecommerce_checkout_service import (Cart, CartItem, CheckoutService,
                                        FakePaymentProvider, IdempotencyConflict,
                                        OrderStatus, WebhookError)
from ecommerce_checkout_service.models import InvalidTransition

SECRET = "whsec_test_only_fake_provider"  # test secret for the fake provider

class CheckoutTests(unittest.TestCase):
    def setUp(self):
        self.provider = FakePaymentProvider(SECRET)
        self.service = CheckoutService(self.provider, SECRET)
        self.cart = Cart([CartItem("a", "A", "50.00")])

    def test_checkout_creates_pending_order(self):
        order, breakdown, replayed = self.service.checkout(self.cart, "key-1")
        self.assertEqual(order.status, OrderStatus.PENDING_PAYMENT)
        self.assertFalse(replayed)
        self.assertEqual(order.total, breakdown.total)
        self.assertEqual(len(self.provider.charges), 1)

    def test_idempotent_replay_returns_same_order_no_second_charge(self):
        first, _, _ = self.service.checkout(self.cart, "key-1")
        second, _, replayed = self.service.checkout(self.cart, "key-1")
        self.assertTrue(replayed)
        self.assertEqual(first.id, second.id)
        self.assertEqual(len(self.provider.charges), 1)

    def test_same_key_different_cart_conflicts(self):
        self.service.checkout(self.cart, "key-1")
        other = Cart([CartItem("b", "B", "99.00")])
        with self.assertRaises(IdempotencyConflict):
            self.service.checkout(other, "key-1")

    def test_empty_cart_rejected(self):
        with self.assertRaises(ValueError):
            self.service.checkout(Cart(), "key-1")

class WebhookTests(unittest.TestCase):
    def setUp(self):
        self.provider = FakePaymentProvider(SECRET)
        self.service = CheckoutService(self.provider, SECRET)
        self.order, _, _ = self.service.checkout(
            Cart([CartItem("a", "A", "50.00")]), "key-1")
        self.payment = self.provider.charges[0]

    def test_signed_webhook_marks_paid(self):
        body, signature = self.provider.build_webhook("payment.succeeded", self.payment)
        result = self.service.handle_webhook(body, signature)
        self.assertTrue(result["applied"])
        self.assertEqual(self.order.status, OrderStatus.PAID)

    def test_duplicate_webhook_handled_once(self):
        body, signature = self.provider.build_webhook("payment.succeeded", self.payment)
        self.service.handle_webhook(body, signature)
        second = self.service.handle_webhook(body, signature)
        self.assertTrue(second["duplicate"])
        self.assertFalse(second["applied"])
        self.assertEqual(self.order.history.count("paid"), 1)

    def test_tampered_body_rejected(self):
        body, signature = self.provider.build_webhook("payment.succeeded", self.payment)
        with self.assertRaises(WebhookError):
            self.service.handle_webhook(body.replace(b"succeeded", b"failed"), signature)

    def test_wrong_secret_rejected(self):
        other = FakePaymentProvider("whsec_some_other_test_secret")
        body, signature = other.build_webhook("payment.succeeded", self.payment)
        with self.assertRaises(WebhookError):
            self.service.handle_webhook(body, signature)

    def test_stale_timestamp_rejected(self):
        old = int(time.time()) - 3600
        body, signature = self.provider.build_webhook(
            "payment.succeeded", self.payment, timestamp=old)
        with self.assertRaises(WebhookError):
            self.service.handle_webhook(body, signature)

    def test_failed_payment_webhook(self):
        body, signature = self.provider.build_webhook("payment.failed", self.payment)
        result = self.service.handle_webhook(body, signature)
        self.assertTrue(result["applied"])
        self.assertEqual(self.order.status, OrderStatus.PAYMENT_FAILED)

    def test_invalid_state_transition_rejected(self):
        with self.assertRaises(InvalidTransition):
            self.order.transition(OrderStatus.FULFILLED)

if __name__ == "__main__":
    unittest.main()
