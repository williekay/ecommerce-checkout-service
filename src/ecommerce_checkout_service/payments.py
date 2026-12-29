"""A FAKE payment provider, labelled as such everywhere it appears.

It moves no money and talks to no network. It exists so the checkout flow,
idempotency, and webhook handling can be exercised end to end offline. The
webhook signing mirrors Stripe's scheme (HMAC-SHA256 over "<timestamp>.<body>",
sent as "t=<ts>,v1=<hex>") so the verification code is the real algorithm,
exercised with a test secret.
"""
from __future__ import annotations
import hashlib
import hmac
import json
import time
import uuid
from decimal import Decimal

class FakePaymentProvider:
    name = "fake-payment-provider (no real money moves)"

    def __init__(self, webhook_secret: str):
        if not webhook_secret:
            raise ValueError("webhook_secret is required")
        self._secret = webhook_secret
        self.charges: list[dict] = []

    def create_payment(self, order_id: str, amount: Decimal, currency: str,
                       card_token: str = "tok_fake_ok") -> dict:
        """Simulate creating a payment. The fake card token "tok_fake_declined"
        declines; anything else succeeds. Returns a payment record whose
        status the webhook later confirms."""
        payment = {
            "id": f"pay_fake_{uuid.uuid4().hex[:16]}",
            "order_id": order_id,
            "amount": str(amount),
            "currency": currency,
            "status": "failed" if card_token == "tok_fake_declined" else "succeeded",
        }
        self.charges.append(payment)
        return payment

    def create_refund(self, payment_id: str, amount: Decimal) -> dict:
        """Fake refund record; moves no money, like everything here."""
        refund = {"id": f"re_fake_{uuid.uuid4().hex[:16]}",
                  "payment_id": payment_id, "amount": str(amount),
                  "status": "succeeded"}
        self.charges.append({"id": refund["id"], "order_id": "",
                             "amount": str(-amount), "currency": "CAD",
                             "status": "refund"})
        return refund

    def sign_webhook(self, body: bytes, timestamp: int | None = None) -> str:
        ts = int(time.time()) if timestamp is None else timestamp
        signed = f"{ts}.".encode() + body
        signature = hmac.new(self._secret.encode(), signed, hashlib.sha256).hexdigest()
        return f"t={ts},v1={signature}"

    def build_webhook(self, event_type: str, payment: dict,
                      timestamp: int | None = None) -> tuple[bytes, str]:
        """Build a signed webhook (body, signature header) as the real
        provider would deliver it. Event ids are unique per call unless the
        caller reuses a body, which is exactly how duplicates happen."""
        event = {"id": f"evt_fake_{uuid.uuid4().hex[:16]}", "type": event_type,
                 "data": payment}
        body = json.dumps(event, sort_keys=True).encode()
        return body, self.sign_webhook(body, timestamp)
