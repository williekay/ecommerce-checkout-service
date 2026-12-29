# Changelog

## 0.2.0

- Pricing promo rules with minimum subtotal (SAVE20) and expiry (STUDENT15); cart remove/set-quantity/clear; refunded status, fake refunds, charge.refunded webhook.
- Catalog + inventory with atomic reservation/release; SQLite products/orders/idempotency keys/processed events (replay survives restart); lifecycle cancel/fulfill/refund; HTTP API with Idempotency-Key; CLI; config; typed errors; structured logging.
- Dockerfile, docker-compose, Makefile, .env.example, docs/, CI Python 3.11/3.12. Tests 16 -> 48.

## 0.1.0

- Initial release: domain core, demo, tests, CI.
