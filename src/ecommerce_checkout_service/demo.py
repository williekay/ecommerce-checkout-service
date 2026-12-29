from __future__ import annotations
from .checkout import CheckoutService
from .models import Cart, CartItem
from .payments import FakePaymentProvider

# Test-only secret for the fake provider's webhook signing. Not a credential;
# nothing real is signed with it.
TEST_SECRET = "whsec_test_only_fake_provider"

def run_demo() -> None:
    provider = FakePaymentProvider(TEST_SECRET)
    service = CheckoutService(provider, TEST_SECRET)
    cart = Cart()
    cart.add(CartItem("sauce-001", "Jerk sauce (sample product)", "12.00", 2))
    cart.add(CartItem("rub-001", "Spice rub (sample product)", "6.00", 1))

    order, breakdown, replayed = service.checkout(cart, idempotency_key="demo-key-1",
                                                  promo_code="WELCOME10")
    print("Ecommerce checkout demo (fake payment provider, no real money)")
    print(f"subtotal CAD {breakdown.subtotal}  discount CAD {breakdown.discount}  "
          f"shipping CAD {breakdown.shipping}  tax CAD {breakdown.tax}  "
          f"total CAD {breakdown.total}")
    print(f"order {order.id}: {order.status.value}, replayed={replayed}")

    # The client retries the exact same checkout (double click / network retry).
    again, _, replayed = service.checkout(cart, idempotency_key="demo-key-1",
                                          promo_code="WELCOME10")
    print(f"retry with same idempotency key: same order={again.id == order.id}, "
          f"replayed={replayed}, charges created={len(provider.charges)}")

    # The provider confirms payment by webhook, then redelivers the same event.
    payment = provider.charges[0]
    body, signature = provider.build_webhook("payment.succeeded", payment)
    first = service.handle_webhook(body, signature)
    print(f"webhook 1: applied={first['applied']}, order={first['order_status']}")
    second = service.handle_webhook(body, signature)
    print(f"webhook 2 (duplicate delivery): duplicate={second['duplicate']}, "
          f"applied={second['applied']}")
    print(f"order history: {' -> '.join(order.history)}")
    print(f"duplicate webhooks handled once: "
          f"{order.history.count('paid') == 1 and second['duplicate']}")

if __name__ == "__main__":
    run_demo()
