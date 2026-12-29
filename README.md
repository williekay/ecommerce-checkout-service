# Ecommerce Checkout Service

I built this around the two ways checkout code loses money in production:
a retried request creating a second order and a second charge, and a
redelivered payment webhook applying twice. The service has a cart, Decimal
pricing with tax and shipping, idempotency keys on checkout, an order state
machine, and Stripe-style signed webhook handling with event deduplication.
The payment provider is fake and labelled as such everywhere: it moves no
money and talks to no network, but the webhook signing is the real
HMAC-SHA256 algorithm, exercised with a test secret.

Python 3.11+, standard library only. No dependencies to install.

## What it does

- Cart with same-SKU merging and price-mismatch rejection.
- Pricing: subtotal, promo discount, shipping (free at or above CAD 80 after
  discount, flat CAD 9.99 below), tax on the discounted subtotal plus
  shipping, all in `Decimal` cents.
- Idempotency keys: replaying a checkout with the same key and the same cart
  returns the original order with no second charge; the same key with a
  different cart is a conflict error, not a silent overwrite.
- Order state machine: pending_payment -> paid / payment_failed / cancelled,
  paid -> fulfilled / cancelled, with every other transition rejected.
- Webhooks: signature verification (`t=<ts>,v1=<hmac>` over
  `"<ts>.<body>"`, constant-time compare, 5-minute timestamp tolerance
  against replays) and event-id deduplication, so a duplicate delivery is
  acknowledged and ignored.

## Architecture

```
  checkout(cart, idempotency_key)
      |
      v
  CheckoutService ---- price_cart (pricing.py)
      |                     subtotal / discount / shipping / tax
      +---- FakePaymentProvider (payments.py, labelled fake)
      |                     creates the payment, signs webhooks
      +---- handle_webhook(body, signature)
                            verify HMAC -> dedupe event id ->
                            order state machine transition
```

The order stays `pending_payment` after checkout and only the verified
webhook moves it to `paid` or `payment_failed`, the same shape as a real
provider integration. A late webhook that would require an illegal transition
(for example success after cancellation) is recorded as processed and changes
nothing, so provider retries stop.

## Quickstart

```bash
python scripts/demo.py
PYTHONPATH=src python -m unittest discover -s tests -v
```

```python
from ecommerce_checkout_service import (Cart, CartItem, CheckoutService,
                                        FakePaymentProvider)

secret = "whsec_test_only_fake_provider"  # test secret, fake provider
provider = FakePaymentProvider(secret)
service = CheckoutService(provider, secret)
cart = Cart([CartItem("sku-1", "Sample product", "50.00")])
order, breakdown, replayed = service.checkout(cart, idempotency_key="req-123")
body, signature = provider.build_webhook("payment.succeeded", provider.charges[0])
service.handle_webhook(body, signature)  # order is now paid
```

## Demo (measured)

`python scripts/demo.py` runs offline against the fake provider with sample
products:

- Cart subtotal CAD 30.00, WELCOME10 discount CAD 3.00, shipping CAD 9.99,
  tax CAD 4.81, total CAD 41.80
- Retrying the same checkout with the same idempotency key returns the same
  order (`replayed=True`) and charges created stays at 1
- First `payment.succeeded` webhook: applied, order paid
- Duplicate delivery of the same webhook: `duplicate=True`, `applied=False`
- Order history `pending_payment -> paid`, with paid appearing exactly once:
  duplicate webhook handled once

## Tests

16 tests, all passing (`PYTHONPATH=src python -m unittest discover -s tests`).
They cover the free-shipping threshold, discount-before-threshold ordering,
tax math, idempotent replay with no second charge, key-reuse conflict, signed
webhook success, duplicate webhook handled once, tampered body and
wrong-secret rejection, stale-timestamp rejection, failed-payment webhook,
and illegal state transitions. The only secret in the codebase is the labelled
test secret for the fake provider.

## Limitations

Honest list:

- The payment provider is fake by design. Swapping in a real provider means
  implementing its API calls and webhook event shapes; the idempotency and
  verification structure carries over.
- In-memory, single-process state: orders, idempotency keys, and processed
  event ids reset on restart. A real deployment persists all three, with a
  uniqueness constraint on the idempotency key and event id.
- One promo code table and one tax rate; no per-region tax, inventory checks,
  refunds, or partial captures.
- Idempotency keys never expire here; production systems expire them after a
  window (Stripe uses 24 hours).

## License

MIT. See [LICENSE](LICENSE).
