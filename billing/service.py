"""Billing actions an owner takes from the Billing page. Each returns a short result for a message.

Rules that keep billing safe:
  * one invoice per payer per month (database constraint), so pressing a button twice never bills twice;
  * drafts are reviewed before anything is sent; nothing is sent automatically;
  * a failed step is saved on the invoice and can be retried; finished steps are never repeated.
"""
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import compute, stripe_api
from .models import AgencyBilling, ClientBilling, Invoice, month_start


def _holder(inv):
    if inv.agency_id:
        return AgencyBilling.objects.get(agency_id=inv.agency_id)
    return ClientBilling.objects.get(client_id=inv.client_id)


def existing(month):
    return {inv.payer_key: inv for inv in Invoice.objects.filter(month=month_start(month))}


def create_drafts(month, who="", only=None):
    """Create Stripe drafts for every billable payer that has no invoice this month (or just `only`, a payer key).
    Returns (made, problems): counts and a list of "name: reason" strings."""
    month = month_start(month)
    have = existing(month)
    made, problems = 0, []
    for p in compute.payers(month):
        if only and p.key != only:
            continue
        inv = have.get(p.key)
        if inv and inv.stripe_invoice_id and inv.lines_added >= len(inv.lines):
            continue  # already done
        if not inv:
            if not p.billable:
                continue
            try:
                with transaction.atomic():
                    inv = Invoice.objects.create(month=month, client=p.client if p.kind == "client" else None,
                                                 agency=p.agency if p.kind == "agency" else None,
                                                 payer_name=p.name, payer_email=p.email, lines=p.lines,
                                                 total_cents=p.total_cents, created_by=who)
            except IntegrityError:
                continue  # someone else just made it
        try:
            holder = _holder(inv)
            cust = stripe_api.ensure_customer(holder, inv.payer_name, inv.payer_email)
            stripe_api.create_draft(inv, cust)
            if inv.error:
                inv.error = ""
                inv.save(update_fields=["error"])
            made += 1
        except stripe_api.StripeError as exc:
            inv.error = str(exc)
            inv.save(update_fields=["error"])
            problems.append(f"{inv.payer_name}: {exc}")
    return made, problems


def send(inv):
    if inv.status != Invoice.DRAFT:
        return f"{inv.payer_name}'s invoice was already sent."
    if not inv.stripe_invoice_id or inv.lines_added < len(inv.lines):
        return f"{inv.payer_name}'s draft isn't finished. Press Create drafts again first."
    try:
        s = stripe_api.send(inv)
    except stripe_api.StripeError as exc:
        inv.error = str(exc)
        inv.save(update_fields=["error"])
        return f"{inv.payer_name}: {exc}"
    inv.status, inv.sent_at, inv.error = Invoice.OPEN, timezone.now(), ""
    inv.hosted_url = s.get("hosted_invoice_url") or inv.hosted_url
    inv.number = s.get("number") or inv.number
    if s.get("status") == "paid":
        inv.status, inv.paid_at = Invoice.PAID, timezone.now()
    inv.save(update_fields=["status", "sent_at", "error", "hosted_url", "number", "paid_at"])
    return ""


def discard(inv):
    """Delete a draft (Stripe and here) so it can be made again with fresh numbers."""
    if inv.status != Invoice.DRAFT:
        return "Only drafts can be deleted. Void a sent invoice instead."
    if inv.stripe_invoice_id:
        try:
            stripe_api.delete_draft(inv)
        except stripe_api.StripeError as exc:
            if "No such invoice" not in str(exc):
                return f"{inv.payer_name}: {exc}"
    inv.delete()
    return ""


def void(inv):
    if inv.status not in (Invoice.OPEN, Invoice.FAILED):
        return "Only sent, unpaid invoices can be voided."
    try:
        stripe_api.void(inv)
    except stripe_api.StripeError as exc:
        return f"{inv.payer_name}: {exc}"
    inv.status = Invoice.VOID
    inv.save(update_fields=["status"])
    return ""


# Stripe webhook event -> our status
EVENT_STATUS = {
    "invoice.paid": Invoice.PAID,
    "invoice.payment_succeeded": Invoice.PAID,
    "invoice.payment_failed": Invoice.FAILED,
    "invoice.voided": Invoice.VOID,
    "invoice.marked_uncollectible": Invoice.FAILED,
    "invoice.finalized": Invoice.OPEN,
    "invoice.sent": Invoice.OPEN,
}
RANK = {Invoice.DRAFT: 0, Invoice.OPEN: 1, Invoice.FAILED: 2, Invoice.PAID: 3, Invoice.VOID: 3}


def apply_event(event):
    """Update our invoice from a Stripe event. Returns what happened, for the log."""
    from .models import StripeEvent
    eid, etype = event.get("id", ""), event.get("type", "")
    if not eid:
        return "ignored: no id"
    try:
        with transaction.atomic():
            StripeEvent.objects.create(event_id=eid, type=etype[:80])
    except IntegrityError:
        return "duplicate"
    status = EVENT_STATUS.get(etype)
    obj = (event.get("data") or {}).get("object") or {}
    if not status or obj.get("object") != "invoice":
        return "ignored"
    inv = Invoice.objects.filter(stripe_invoice_id=obj.get("id", "")).first()
    if not inv:
        qr = (obj.get("metadata") or {}).get("qr_invoice")
        inv = Invoice.objects.filter(pk=qr).first() if qr and str(qr).isdigit() else None
    if not inv:
        return "unknown invoice"
    # Events can arrive out of order: never move backwards (paid stays paid), except a failed payment can later succeed.
    if RANK[status] < RANK[inv.status] and not (inv.status == Invoice.FAILED and status == Invoice.PAID):
        return "kept"
    inv.status = status
    inv.hosted_url = obj.get("hosted_invoice_url") or inv.hosted_url
    inv.number = obj.get("number") or inv.number
    if status == Invoice.PAID and not inv.paid_at:
        inv.paid_at = timezone.now()
    if status == Invoice.OPEN and not inv.sent_at:
        inv.sent_at = timezone.now()
    inv.save(update_fields=["status", "hosted_url", "number", "paid_at", "sent_at"])
    return status
