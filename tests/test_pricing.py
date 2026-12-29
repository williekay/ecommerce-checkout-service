import unittest
from decimal import Decimal
from ecommerce_checkout_service import Cart, CartItem, price_cart

def cart(*items):
    c = Cart()
    for item in items:
        c.add(item)
    return c

class PricingTests(unittest.TestCase):
    def test_free_shipping_at_threshold(self):
        breakdown = price_cart(cart(CartItem("a", "A", "80.00")))
        self.assertEqual(breakdown.shipping, Decimal("0.00"))
        self.assertEqual(breakdown.tax, Decimal("10.40"))
        self.assertEqual(breakdown.total, Decimal("90.40"))

    def test_flat_shipping_below_threshold_taxed(self):
        breakdown = price_cart(cart(CartItem("a", "A", "12.00", 2),
                                    CartItem("b", "B", "6.00")))
        self.assertEqual(breakdown.subtotal, Decimal("30.00"))
        self.assertEqual(breakdown.shipping, Decimal("9.99"))
        self.assertEqual(breakdown.tax, Decimal("5.20"))  # 13% of 39.99
        self.assertEqual(breakdown.total, Decimal("45.19"))

    def test_promo_discount_before_shipping_threshold(self):
        # 85.00 - 10% = 76.50, below the free-shipping threshold.
        breakdown = price_cart(cart(CartItem("a", "A", "85.00")), promo_code="WELCOME10")
        self.assertEqual(breakdown.discount, Decimal("8.50"))
        self.assertEqual(breakdown.shipping, Decimal("9.99"))

    def test_unknown_promo_rejected(self):
        with self.assertRaises(ValueError):
            price_cart(cart(CartItem("a", "A", "10.00")), promo_code="NOPE")

    def test_cart_merges_same_sku(self):
        c = cart(CartItem("a", "A", "10.00"), CartItem("a", "A", "10.00", 2))
        self.assertEqual(len(c.items), 1)
        self.assertEqual(c.subtotal, Decimal("30.00"))

if __name__ == "__main__":
    unittest.main()
