from __future__ import annotations
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from enum import Enum

CENT = Decimal("0.01")
def money(value) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)

@dataclass(frozen=True)
class CartItem:
    sku: str
    name: str
    unit_price: Decimal
    quantity: int = 1
    def __post_init__(self):
        object.__setattr__(self, "unit_price", money(self.unit_price))
        if self.quantity <= 0:
            raise ValueError("quantity must be positive")
        if self.unit_price < 0:
            raise ValueError("unit_price cannot be negative")
    @property
    def amount(self) -> Decimal:
        return money(self.unit_price * self.quantity)

@dataclass
class Cart:
    items: list[CartItem] = field(default_factory=list)
    def add(self, item: CartItem) -> None:
        for existing in self.items:
            if existing.sku == item.sku:
                if existing.unit_price != item.unit_price:
                    raise ValueError(f"price mismatch for sku {item.sku}")
                self.items.remove(existing)
                self.items.append(CartItem(item.sku, item.name, item.unit_price,
                                           existing.quantity + item.quantity))
                return
        self.items.append(item)
    @property
    def subtotal(self) -> Decimal:
        return money(sum((i.amount for i in self.items), Decimal("0")))

class OrderStatus(Enum):
    PENDING_PAYMENT = "pending_payment"
    PAID = "paid"
    FULFILLED = "fulfilled"
    CANCELLED = "cancelled"
    PAYMENT_FAILED = "payment_failed"

# The order state machine. Anything not listed here is rejected, so an order
# can never jump cancelled -> paid or fulfilled -> pending, however the
# events arrive.
TRANSITIONS = {
    OrderStatus.PENDING_PAYMENT: {OrderStatus.PAID, OrderStatus.PAYMENT_FAILED,
                                  OrderStatus.CANCELLED},
    OrderStatus.PAYMENT_FAILED: {OrderStatus.PENDING_PAYMENT, OrderStatus.CANCELLED},
    OrderStatus.PAID: {OrderStatus.FULFILLED, OrderStatus.CANCELLED},
    OrderStatus.FULFILLED: set(),
    OrderStatus.CANCELLED: set(),
}

class InvalidTransition(Exception):
    pass

@dataclass
class Order:
    id: str
    items: list[CartItem]
    total: Decimal
    currency: str = "CAD"
    status: OrderStatus = OrderStatus.PENDING_PAYMENT
    payment_id: str | None = None
    history: list[str] = field(default_factory=lambda: [OrderStatus.PENDING_PAYMENT.value])

    def transition(self, target: OrderStatus) -> None:
        if target not in TRANSITIONS[self.status]:
            raise InvalidTransition(
                f"order {self.id}: {self.status.value} -> {target.value} is not allowed")
        self.status = target
        self.history.append(target.value)
