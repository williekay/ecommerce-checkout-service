# API notes

GET /health /metrics /products?q=&in_stock=1&limit=&offset= /orders?status=&limit=&offset= /orders/{id}. POST /products, /quote {items,promo_code}, /checkout (Idempotency-Key header), /orders/{id}/cancel|fulfill|refund|simulate-payment, /webhooks/payment (raw body + X-Webhook-Signature), /seed.

All responses are JSON. List endpoints accept `limit`/`offset` and return `{items, total, limit, offset}`. Errors return `{error, detail}` (400 validation, 404 not_found, 409 conflict). `GET /health` and `GET /metrics` exist on every service. Seed/demo data is synthetic and labelled in the payloads.
