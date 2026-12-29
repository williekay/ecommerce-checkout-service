"""CLI: serve, demo (default), seed, products, quote, checkout, orders."""
from __future__ import annotations
import argparse
import json
import sys
from .api import serve_api
from .config import AppConfig
from .demo import run_demo
from .errors import AppError
from .service import StoreService

def _parse_items(raw: str) -> list[dict]:
    items = []
    for chunk in raw.split(","):
        sku, _, qty = chunk.partition(":")
        items.append({"sku": sku.strip(), "quantity": int(qty or "1")})
    return items

def build_parser():
    parser = argparse.ArgumentParser(prog="ecommerce-checkout-service")
    parser.add_argument("--config")
    parser.add_argument("--db")
    sub = parser.add_subparsers(dest="command")
    serve = sub.add_parser("serve"); serve.add_argument("--host"); serve.add_argument("--port", type=int)
    sub.add_parser("demo"); sub.add_parser("seed")
    sub.add_parser("products")
    quote = sub.add_parser("quote"); quote.add_argument("items", help="sku:qty,sku:qty"); quote.add_argument("--promo")
    checkout = sub.add_parser("checkout"); checkout.add_argument("items"); checkout.add_argument("--key", required=True); checkout.add_argument("--promo"); checkout.add_argument("--pay", action="store_true", help="also deliver the fake payment webhook")
    orders = sub.add_parser("orders"); orders.add_argument("--status")
    return parser

def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command in (None, "demo"):
            run_demo(); return 0
        config = AppConfig.load(args.config, db_path=args.db)
        service = StoreService(config)
        if args.command == "serve":
            serve_api(service, args.host or config.host, args.port or config.port)
        elif args.command == "seed":
            print(json.dumps(service.seed(), indent=2))
        elif args.command == "products":
            print(json.dumps(service.list_products(), indent=2))
        elif args.command == "quote":
            print(json.dumps(service.quote(_parse_items(args.items), args.promo), indent=2))
        elif args.command == "checkout":
            result = service.checkout(_parse_items(args.items), args.key, args.promo)
            if args.pay and not result["replayed"]:
                result["webhook"] = service.simulate_payment_webhook(result["id"])
                result = {**service.get_order(result["id"]), "webhook": result["webhook"]}
            print(json.dumps(result, indent=2))
        elif args.command == "orders":
            print(json.dumps(service.list_orders(status=args.status), indent=2))
        return 0
    except AppError as exc:
        print(f"error: {exc}", file=sys.stderr); return 2

if __name__ == "__main__":
    raise SystemExit(main())
