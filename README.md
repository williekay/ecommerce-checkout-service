# Ecommerce Checkout Service

I built this around the two ways checkout code loses money in production:
a retried request creating a second order and a second charge, and a
redelivered payment webhook applying twice. The service has a catalog with
inventory, Decimal pricing with tax/shipping/promo rules, idempotency keys
on checkout, an order state machine with cancel/fulfill/refund, and
Stripe-style signed webhook handling with event deduplication. Orders,
idempotency keys, and processed events persist in SQLite, because an
idempotency key that evaporates on restart is not an idempotency key.

The payment provider is fake and labelled as such everywhere: it moves no
money and talks to no network, but the webhook signing is the real
HMAC-SHA256 algorithm, exercised with a test secret.

Python 3.11+, standard library only. No dependencies to install.

## What it does

- Catalog-priced checkout: requests name SKUs and quantities; prices come
  from the catalog, never the client. Stock is reserved atomically (all
  lines or none) and released on cancel or failed payment.
- Pricing: subtotal, promo discount, shipping (free at/above CAD 80 after
  discount, flat CAD 9.99 below), tax on discounted subtotal plus shipping,
  all in `Decimal` cents. Promo rules include minimum subtotal (`SAVE20`
  needs CAD 100) and expiry (`STUDENT15` is expired on purpose so the expiry
  path is exercised, not just described).
- Idempotency keys: same key + same cart returns the original order, no
  second charge, no second stock reservation, even across restarts; same
  key + different cart is a 409 conflict.
- Order state machine: pending_payment -> paid/payment_failed/cancelled,
  paid -> fulfilled/cancelled/refunded, fulfilled -> refunded; everything
  else rejected.
- Webhooks: signature verification (`t=<ts>,v1=<hmac>` over `"<ts>.<body>"`,
  constant-time compare, 5-minute tolerance) and event-id deduplication.

## Architecture

```mermaid
flowchart TD
    Client --> API[api.py /products /quote /checkout /orders /webhooks]
    CLI[cli.py] --> Service
    API --> Service[service.py StoreService: catalog pricing, inventory, lifecycle]
    Service --> Core[checkout.py: idempotency, webhook verify/dedupe]
    Service --> Pricing[pricing.py Decimal tax/shipping/promo]
    Service --> Repo[repository.py SQLite products/orders/keys/events]
    Core --> Provider[payments.py FAKE provider, real HMAC signing]
    Core --> Models[models.py Cart, Order state machine]
    Config[config.py env/JSON] --> Service
```

The order stays `pending_payment` until the verified webhook moves it to
`paid`/`payment_failed`, the same shape as a real provider. A late webhook
requiring an illegal transition is recorded as processed and changes
nothing, so provider retries stop. See [docs/api.md](docs/api.md).

## Quickstart

```bash
python scripts/demo.py
PYTHONPATH=src python -m unittest discover -s tests -v   # 48 tests
PYTHONPATH=src python -m ecommerce_checkout_service seed
PYTHONPATH=src python -m ecommerce_checkout_service serve   # HTTP API :8080
make test && make demo
docker compose up --build
```

Docker build and run verified Dec 29, 2026: image `williekay/ecommerce-checkout-service:local` built from this Dockerfile and the container health endpoint returned 200.

Config: `CHECKOUT_HOST/PORT/DB_PATH/LOG_LEVEL`, JSON via `--config`, and
`CHECKOUT_WEBHOOK_SECRET` from the environment in any real deployment (the
built-in default is a labelled test secret for the fake provider only).

## API example (real output)

```bash
$ PYTHONPATH=src python -m ecommerce_checkout_service --db /tmp/store.db seed
{"seeded_products": 4, "synthetic": true}
$ curl -s -X POST localhost:8080/checkout -H 'Idempotency-Key: demo-1' \
    -d '{"items": [{"sku": "sauce-001", "quantity": 2}], "promo_code": "WELCOME10"}'
{"id": "ord_...", "status": "pending_payment", "total": "35.70", ...,
 "replayed": false, "breakdown": {"subtotal": "24.00", "discount": "2.40",
 "shipping": "9.99", "tax": "4.11", "total": "35.70", "currency": "CAD"}}
# Same request again: same order, "replayed": true, stock unchanged.
$ curl -s -X POST localhost:8080/orders/<id>/simulate-payment -d '{}'
{"duplicate": false, "applied": true, "order_status": "paid", ...}
```

## Demo (measured)

`python scripts/demo.py`, offline against the fake provider, re-run here:

- Subtotal CAD 30.00, WELCOME10 discount CAD 3.00, shipping CAD 9.99,
  tax CAD 4.81, total CAD 41.80
- Retry with the same idempotency key: same order, `replayed=True`,
  charges created stays at 1
- First `payment.succeeded` webhook applied, order paid; duplicate
  delivery `duplicate=True`, `applied=False`; history shows paid once

## Tests

48 tests, all passing: pricing thresholds, promo minimum/expiry, cart
mutation, idempotent replay including across a repository reopen, conflict,
stock reserve/release, webhook success/duplicate/tamper/stale timestamp,
lifecycle transitions, catalog search/pagination, config, HTTP API end to
end, CLI. The only secret in the codebase is the labelled test secret.

## Design decisions and tradeoffs

- **Prices from the catalog, never the request**: the "edit the price in
  the JSON" hole is closed by construction.
- **Uniqueness in the schema**: idempotency keys and event ids are primary
  keys, so dedupe does not depend on one process remembering.
- **Reserve before charge, release on failure**: stock held by a failed
  payment goes back; the alternative oversells quietly.

## Limitations

- Fake provider by design; a real one means implementing its API/event
  shapes. The idempotency/verification structure carries over.
- Lifecycle changes act on orders live in this process; an order persisted
  by an earlier process is readable and replayable, but transitions return
  a clear conflict. Production would load the aggregate from storage.
- One tax rate; no per-region tax, partial captures, or multi-currency.
- Idempotency keys never expire here (Stripe uses 24 hours).

## Roadmap

- Load order aggregates from SQLite so lifecycle works across restarts.
- Idempotency-key expiry and partial refunds.
- Real provider adapter behind the same interface, sandbox mode only.

## License

MIT. See [LICENSE](LICENSE).
