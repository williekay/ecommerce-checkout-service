from __future__ import annotations
from dataclasses import dataclass
from decimal import Decimal
from .models import Cart, money

FREE_SHIPPING_THRESHOLD = Decimal("80.00")
FLAT_SHIPPING = Decimal("9.99")
PROMO_CODES = {"WELCOME10": Decimal("10")}  # percent off the subtotal

@dataclass(frozen=True)
class PriceBreakdown:
    subtotal: Decimal
    discount: Decimal
    shipping: Decimal
    tax: Decimal
    total: Decimal

def price_cart(cart: Cart, tax_rate: Decimal = Decimal("0.13"),
               promo_code: str | None = None) -> PriceBreakdown:
    """Subtotal, promo discount, shipping, tax, total. All Decimal, cents.

    Shipping is free at or above the threshold (after discount), flat below
    it, and zero for an empty cart. Tax applies to the discounted subtotal
    plus shipping, the common Canadian treatment.
    """
    tax_rate = Decimal(str(tax_rate))
    if tax_rate < 0:
        raise ValueError("tax_rate cannot be negative")
    subtotal = cart.subtotal
    discount = Decimal("0.00")
    if promo_code is not None:
        if promo_code not in PROMO_CODES:
            raise ValueError(f"unknown promo code: {promo_code}")
        discount = money(subtotal * PROMO_CODES[promo_code] / Decimal("100"))
    discounted = money(subtotal - discount)
    if subtotal == 0:
        shipping = Decimal("0.00")
    elif discounted >= FREE_SHIPPING_THRESHOLD:
        shipping = Decimal("0.00")
    else:
        shipping = FLAT_SHIPPING
    tax = money((discounted + shipping) * tax_rate)
    total = money(discounted + shipping + tax)
    return PriceBreakdown(subtotal, discount, shipping, tax, total)
