from __future__ import annotations
from dataclasses import dataclass
from decimal import Decimal
from .models import Cart, money

FREE_SHIPPING_THRESHOLD = Decimal("80.00")
FLAT_SHIPPING = Decimal("9.99")
# percent off, minimum subtotal, optional expiry (ISO date). WELCOME10 is the
# original code; SAVE20 needs a real basket; STUDENT15 is expired on purpose
# so the expiry path is exercised by tests and the demo, not just described.
PROMO_CODES = {"WELCOME10": Decimal("10")}
PROMO_RULES = {
    "WELCOME10": {"percent": Decimal("10"), "min_subtotal": Decimal("0"), "expires": None},
    "SAVE20": {"percent": Decimal("20"), "min_subtotal": Decimal("100.00"), "expires": None},
    "STUDENT15": {"percent": Decimal("15"), "min_subtotal": Decimal("0"), "expires": "2020-01-01"},
}

@dataclass(frozen=True)
class PriceBreakdown:
    subtotal: Decimal
    discount: Decimal
    shipping: Decimal
    tax: Decimal
    total: Decimal

def price_cart(cart: Cart, tax_rate: Decimal = Decimal("0.13"),
               promo_code: str | None = None, *, today=None) -> PriceBreakdown:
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
        rule = PROMO_RULES.get(promo_code)
        if rule is None:
            raise ValueError(f"unknown promo code: {promo_code}")
        if subtotal < rule["min_subtotal"]:
            raise ValueError(
                f"promo {promo_code} needs a subtotal of at least {rule['min_subtotal']}")
        if rule["expires"] is not None:
            from datetime import date
            current = today or date.today()
            if current.isoformat() > rule["expires"]:
                raise ValueError(f"promo {promo_code} expired on {rule['expires']}")
        discount = money(subtotal * rule["percent"] / Decimal("100"))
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
