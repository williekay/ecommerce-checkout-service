"""HTTP JSON API (stdlib http.server).

Routes: GET /health /metrics /products /orders /orders/{id},
POST /products /quote /checkout /orders/{id}/cancel|fulfill|refund
     /orders/{id}/simulate-payment /webhooks/payment /seed.
Checkout requires an Idempotency-Key header, mirroring real payment APIs.
"""
from __future__ import annotations
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse
from .errors import AppError, NotFoundError, ValidationError
from .service import StoreService

def _page(query):
    try:
        return {"limit": int(query.get("limit", ["50"])[0]),
                "offset": int(query.get("offset", ["0"])[0])}
    except ValueError as exc:
        raise ValidationError("limit/offset must be integers") from exc

def make_handler(service: StoreService):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def log_message(self, *args):
            pass
        def _send(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def _raw(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > 262144:
                raise ValidationError("request body too large")
            return self.rfile.read(length) if length else b""
        def _body(self):
            raw = self._raw() or b"{}"
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValidationError("body must be JSON") from exc
            if not isinstance(data, dict):
                raise ValidationError("body must be a JSON object")
            return data
        def _route(self, method):
            parsed = urlparse(self.path)
            parts = [unquote(p) for p in parsed.path.split("/") if p]
            query = parse_qs(parsed.query)
            try:
                if method == "GET" and parts == ["health"]:
                    self._send(200, service.health())
                elif method == "GET" and parts == ["metrics"]:
                    self._send(200, service.metrics_snapshot())
                elif method == "GET" and parts == ["products"]:
                    self._send(200, service.list_products(
                        query=query.get("q", [""])[0],
                        in_stock_only=query.get("in_stock", [""])[0] == "1",
                        **_page(query)))
                elif method == "POST" and parts == ["products"]:
                    d = self._body()
                    self._send(201, service.add_product(
                        str(d.get("sku", "")), str(d.get("name", "")),
                        str(d.get("unit_price", "")), int(d.get("stock", 0))))
                elif method == "POST" and parts == ["quote"]:
                    d = self._body()
                    self._send(200, service.quote(d.get("items", []), d.get("promo_code")))
                elif method == "POST" and parts == ["checkout"]:
                    d = self._body()
                    key = self.headers.get("Idempotency-Key") or d.get("idempotency_key", "")
                    self._send(201, service.checkout(
                        d.get("items", []), str(key), d.get("promo_code"),
                        str(d.get("card_token", "tok_fake_ok"))))
                elif method == "GET" and parts == ["orders"]:
                    self._send(200, service.list_orders(
                        status=query.get("status", [None])[0], **_page(query)))
                elif method == "GET" and len(parts) == 2 and parts[0] == "orders":
                    self._send(200, service.get_order(parts[1]))
                elif method == "POST" and len(parts) == 3 and parts[0] == "orders" \
                        and parts[2] in ("cancel", "fulfill", "refund"):
                    self._body()
                    self._send(200, getattr(service, parts[2])(parts[1]))
                elif method == "POST" and len(parts) == 3 and parts[0] == "orders" \
                        and parts[2] == "simulate-payment":
                    d = self._body()
                    self._send(200, service.simulate_payment_webhook(
                        parts[1], succeed=bool(d.get("succeed", True))))
                elif method == "POST" and parts == ["webhooks", "payment"]:
                    body = self._raw()
                    signature = self.headers.get("X-Webhook-Signature", "")
                    self._send(200, service.handle_webhook(body, signature))
                elif method == "POST" and parts == ["seed"]:
                    self._body()
                    self._send(201, service.seed())
                else:
                    raise NotFoundError(f"no route {method} {parsed.path}")
            except AppError as exc:
                self._send(exc.status, {"error": exc.code, "detail": str(exc)})
            except (ValueError, TypeError) as exc:
                self._send(400, {"error": "validation_error", "detail": str(exc)})
            except Exception as exc:
                self._send(500, {"error": "internal_error", "detail": str(exc)})
        def do_GET(self):
            self._route("GET")
        def do_POST(self):
            self._route("POST")
    return Handler

def create_server(service, host, port):
    return ThreadingHTTPServer((host, port), make_handler(service))

def serve_api(service, host, port):
    server = create_server(service, host, port)
    print(f"HTTP API on http://{host}:{port} (GET /health /products /orders)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()
