"""The small slice of Stripe's API that billing uses, over HTTPS (no Stripe library needed).

Every write carries an idempotency key built from our own invoice id, so a retry after a timeout never makes a
second customer, invoice or line in Stripe. Our Invoice row records how far it got (stripe_invoice_id,
lines_added), so "Create drafts" can simply be pressed again after an error.
"""
import hashlib
import hmac
import time

import httpx

from core import conf

API = "https://api.stripe.com/v1"
TRANSPORT = None  # tests swap in httpx.MockTransport
TOLERANCE = 300   # seconds a webhook signature stays valid


class StripeError(Exception):
    pass


def key():
    return (conf.get("STRIPE_SECRET_KEY") or "").strip()


def configured():
    return key().startswith(("sk_", "rk_"))


def test_mode():
    return key().startswith(("sk_test_", "rk_test_"))


def _req(method, path, data=None, idem=None):
    if not configured():
        raise StripeError("Stripe isn't connected yet. Add the secret key on the Billing setup page.")
    headers = {"Stripe-Version": "2024-06-20"}
    if idem:
        headers["Idempotency-Key"] = idem
    try:
        with httpx.Client(transport=TRANSPORT, timeout=30, auth=(key(), "")) as c:
            r = c.request(method, API + path, data=data, headers=headers)
    except httpx.HTTPError as exc:
        raise StripeError(f"Couldn't reach Stripe ({exc.__class__.__name__}). Nothing was lost; try again.") from exc
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code >= 400:
        msg = (body.get("error") or {}).get("message") or f"Stripe said HTTP {r.status_code}"
        raise StripeError(msg)
    return body


def ensure_customer(holder, name, email):
    """The Stripe customer for a ClientBilling or AgencyBilling row, made once and remembered."""
    if holder.stripe_customer_id:
        return holder.stripe_customer_id
    kind = holder.__class__.__name__.lower()
    c = _req("POST", "/customers", {"name": name, "email": email, "metadata[qr_payer]": f"{kind}:{holder.pk}"},
             idem=f"qr-cust-{kind}-{holder.pk}")
    holder.stripe_customer_id = c["id"]
    holder.save(update_fields=["stripe_customer_id"])
    return c["id"]


def create_draft(inv, customer_id, days_due=7):
    """Make (or finish making) the draft invoice in Stripe. Safe to call again after a failure."""
    if not inv.stripe_invoice_id:
        s = _req("POST", "/invoices", {
            "customer": customer_id, "collection_method": "send_invoice", "days_until_due": days_due,
            "auto_advance": "false", "pending_invoice_items_behavior": "exclude",
            "description": f"GearBoost Marketing, {inv.month:%B %Y}",
            "metadata[qr_invoice]": str(inv.pk), "metadata[qr_month]": inv.month.isoformat(),
        }, idem=f"qr-inv-{inv.pk}-create")
        inv.stripe_invoice_id = s["id"]
        inv.save(update_fields=["stripe_invoice_id"])
    for i, line in enumerate(inv.lines):
        if i < inv.lines_added:
            continue
        _req("POST", "/invoiceitems", {
            "customer": customer_id, "invoice": inv.stripe_invoice_id, "amount": int(line["cents"]),
            "currency": "usd", "description": line["description"][:500],
        }, idem=f"qr-inv-{inv.pk}-line-{i}")
        inv.lines_added = i + 1
        inv.save(update_fields=["lines_added"])
    return inv


def send(inv):
    """Finalize the draft and have Stripe email it. Returns Stripe's invoice."""
    s = _req("POST", f"/invoices/{inv.stripe_invoice_id}/finalize", {"auto_advance": "true"},
             idem=f"qr-inv-{inv.pk}-finalize")
    s = _req("POST", f"/invoices/{inv.stripe_invoice_id}/send", {}, idem=f"qr-inv-{inv.pk}-send") or s
    return s


def delete_draft(inv):
    _req("DELETE", f"/invoices/{inv.stripe_invoice_id}")


def void(inv):
    return _req("POST", f"/invoices/{inv.stripe_invoice_id}/void", {}, idem=f"qr-inv-{inv.pk}-void")


def verify_signature(payload: bytes, header: str, secret: str, now=None):
    """Check Stripe's webhook signature (Stripe-Signature: t=...,v1=...). Raises StripeError when it doesn't match."""
    if not secret:
        raise StripeError("No webhook signing secret saved.")
    parts = {}
    for item in (header or "").split(","):
        k, _, v = item.strip().partition("=")
        parts.setdefault(k, []).append(v)
    try:
        ts = int(parts.get("t", ["0"])[0])
    except ValueError:
        raise StripeError("Bad signature header.")
    now = int(now if now is not None else time.time())
    if abs(now - ts) > TOLERANCE:
        raise StripeError("Signature too old.")
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, v) for v in parts.get("v1", [])):
        raise StripeError("Signature doesn't match.")
