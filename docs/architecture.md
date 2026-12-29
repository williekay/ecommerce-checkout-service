# Architecture

Domain core (cart, pricing, order state machine) has no I/O. CheckoutService owns idempotency and webhook verification against a labelled fake provider. StoreService adds catalog pricing, inventory reservation, persistence, and lifecycle. SQLite enforces idempotency-key and event-id uniqueness in the schema.

Layers, outside in: `cli.py` / `api.py` (transport) -> `service.py` (validation, orchestration, metrics, structured logging) -> domain core (pure rules/state machines) and `repository.py` (SQLite). `config.py` loads env/JSON config, `errors.py` defines typed errors mapped to HTTP status codes and CLI exit code 2, `observability.py` provides JSON-lines logging plus counters behind `/metrics`. Python 3.11+ standard library only.
