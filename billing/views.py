import json
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.cache import cache
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from core import conf, security
from core.crypto import encrypt
from core.models import AppSettings, Agency, Client

from . import compute, service, stripe_api
from .models import AgencyBilling, ClientBilling, Invoice, month_start

owner_required = user_passes_test(lambda u: u.is_active and u.is_superuser)


def _month(request):
    raw = request.GET.get("month") or request.POST.get("month") or ""
    try:
        y, m = (int(x) for x in raw.split("-")[:2])
        return date(y, m, 1)
    except (ValueError, TypeError):
        # Months are billed after the work: open on last month.
        return month_start(month_start() - date.resolution)


def _back(month):
    cache.delete("qr-billing-badge")
    return redirect(reverse("billing:home") + f"?month={month:%Y-%m}")


def _cents(raw):
    """'60', '60.00', '$1,200' -> cents. None when it isn't a sensible amount."""
    s = (raw or "").replace("$", "").replace(",", "").strip()
    if s == "":
        return 0
    try:
        v = round(float(s) * 100)
    except ValueError:
        return None
    return v if 0 <= v <= 10_000_000 else None


@login_required
@owner_required
def home(request):
    month = _month(request)
    if request.method == "POST":
        do = request.POST.get("do")
        if do == "create":
            made, problems = service.create_drafts(month, request.user.get_username(), only=request.POST.get("payer") or None)
            if made:
                messages.success(request, f"Made {made} draft{'s' if made != 1 else ''} in Stripe. Review, then send.")
            for p in problems:
                messages.error(request, p)
            if not made and not problems:
                messages.info(request, "Nothing new to make for this month.")
            security.action(request, f"Billing: created {made} draft(s) for {month:%b %Y}")
        elif do in ("send", "discard", "void"):
            inv = get_object_or_404(Invoice, id=request.POST.get("invoice"))
            err = getattr(service, do)(inv)
            if err:
                messages.error(request, err)
            else:
                done = {"send": "Sent {}'s invoice.", "discard": "Deleted the draft for {}.", "void": "Voided {}'s invoice."}[do]
                messages.success(request, done.format(inv.payer_name))
                security.action(request, f"Billing: {do} {inv.payer_name} {inv.month:%b %Y}")
        elif do == "bill_anyway":
            from core.checklists import closeout_status
            from core.models import MonthCloseout
            client = get_object_or_404(Client, id=request.POST.get("client"))
            ab = compute.agency_billing(client.agency)
            if ab and ab.mode == AgencyBilling.PARTNER:
                messages.error(request, "Wholesale clients are only billed once their month is closed out at 75% or more.")
                return _back(month)
            row, _ = MonthCloseout.objects.get_or_create(client=client, month=month)
            row.bill_anyway_by, row.bill_anyway_at = request.user.get_username(), timezone.now()
            row.save(update_fields=["bill_anyway_by", "bill_anyway_at"])
            reason = closeout_status(client, month)["reason"]
            security.action(request, f"Billing: bill {client.name} {month:%b %Y} anyway ({reason})")
            messages.success(request, f"{client.name} can be billed for {month:%B} even though: {reason}.")
        elif do == "send_all":
            sent, errs = 0, []
            for inv in Invoice.objects.filter(month=month, status=Invoice.DRAFT):
                err = service.send(inv)
                if err:
                    errs.append(err)
                else:
                    sent += 1
            if sent:
                messages.success(request, f"Sent {sent} invoice{'s' if sent != 1 else ''}.")
            for e in errs:
                messages.error(request, e)
            security.action(request, f"Billing: sent {sent} invoice(s) for {month:%b %Y}")
        return _back(month)

    have = service.existing(month)
    rows = []
    for p in compute.payers(month):
        rows.append({"p": p, "inv": have.pop(p.key, None)})
    orphans = list(have.values())  # invoices whose payer no longer computes (client removed, moved agency...)
    invoices = [r["inv"] for r in rows if r["inv"]] + orphans
    drafts = [i for i in invoices if i.status == Invoice.DRAFT]
    to_make = [r for r in rows if r["p"].billable and not r["inv"]]
    prev = (month.replace(day=1) - date.resolution).replace(day=1)
    nxt = (month.replace(day=28) + date.resolution * 5).replace(day=1)
    return render(request, "billing/home.html", {
        "month": month, "prev": prev, "next": nxt, "rows": rows, "orphans": orphans,
        "drafts": drafts, "to_make": to_make,
        "expected": sum(r["p"].total_cents for r in rows if r["p"].billable),
        "billed": sum(i.total_cents for i in invoices if i.status != Invoice.VOID),
        "paid": sum(i.total_cents for i in invoices if i.status == Invoice.PAID),
        "configured": stripe_api.configured(), "test_mode": stripe_api.test_mode(),
        "money": compute.money,
    })


@login_required
@owner_required
def plans(request):
    if request.method == "POST":
        cache.delete("qr-billing-badge")
        do = request.POST.get("do")
        if do == "client":
            client = get_object_or_404(Client, id=request.POST.get("client"))
            cb, _ = ClientBilling.objects.get_or_create(client=client)
            price, extra = _cents(request.POST.get("price")), _cents(request.POST.get("extra"))
            if price is None or extra is None:
                messages.error(request, "Prices must be dollar amounts, like 450 or 450.00.")
                return redirect(reverse("billing:plans") + f"#c{client.id}")
            cb.price_cents, cb.extra_site_cents = price, extra
            cb.bill_email = request.POST.get("email", "").strip()[:254]
            cb.bill_name = " ".join(request.POST.get("bill_name", "").split())[:200]
            cb.paused = request.POST.get("paused") == "1"
            cb.note = request.POST.get("note", "").strip()[:300]
            raw = request.POST.get("starts", "")
            try:
                cb.starts_on = date.fromisoformat(raw + "-01") if raw else None
            except ValueError:
                cb.starts_on = None
            try:
                cb.full_clean(exclude=["client"])
            except Exception:
                messages.error(request, "Check the billing email.")
                return redirect(reverse("billing:plans") + f"#c{client.id}")
            cb.save()
            messages.success(request, f"Saved {client.name}: {compute.money(cb.price_cents)} a month.")
            return redirect(reverse("billing:plans") + f"#c{client.id}")
        if do == "agency":
            agency = get_object_or_404(Agency, id=request.POST.get("agency"))
            ab, _ = AgencyBilling.objects.get_or_create(agency=agency)
            mode = request.POST.get("mode")
            if mode in dict(AgencyBilling.MODES):
                ab.mode = mode
            vals = {f: _cents(request.POST.get(f)) for f in ("ess", "gro", "aut", "extra")}
            if any(v is None for v in vals.values()):
                messages.error(request, "Rates must be dollar amounts.")
                return redirect(reverse("billing:plans") + f"#a{agency.id}")
            ab.rate_essentials_cents, ab.rate_growth_cents = vals["ess"], vals["gro"]
            ab.rate_authority_cents, ab.extra_site_cents = vals["aut"], vals["extra"]
            ab.bill_email = request.POST.get("email", "").strip()[:254]
            ab.bill_name = " ".join(request.POST.get("bill_name", "").split())[:200]
            ab.save()
            messages.success(request, f"Saved {agency.name}.")
            return redirect(reverse("billing:plans") + f"#a{agency.id}")
        if do == "stripe":
            app = AppSettings.load()
            k = request.POST.get("secret", "").strip()
            w = request.POST.get("webhook", "").strip()
            if k and not k.startswith(("sk_", "rk_")):
                messages.error(request, "That doesn't look like a Stripe secret key (it starts with sk_ or rk_).")
                return redirect(reverse("billing:plans") + "#stripe")
            fields = []
            if k:
                app.stripe_key_enc = encrypt(k)
                fields.append("stripe_key_enc")
            if w:
                app.stripe_webhook_secret_enc = encrypt(w)
                fields.append("stripe_webhook_secret_enc")
            if fields:
                app.updated_by = request.user.get_username()
                app.save(update_fields=[*fields, "updated_by", "updated_at"])
                conf.clear()
                security.action(request, "Billing: Stripe keys saved")
                messages.success(request, "Saved. " + ("Test mode: no real money moves." if stripe_api.test_mode() else "Live mode."))
            return redirect(reverse("billing:plans") + "#stripe")

    agencies = list(Agency.objects.all())
    for a in agencies:
        a.b = compute.agency_billing(a)
    clients = list(Client.objects.select_related("agency").prefetch_related("sites").order_by("name"))
    bills = {b.client_id: b for b in ClientBilling.objects.all()}
    own, partner = [], []
    for c in clients:
        ab = compute.agency_billing(c.agency)
        c.b = bills.get(c.id)
        c.site_count = len(c.sites.all())
        (partner if ab and ab.mode == AgencyBilling.PARTNER else own).append(c)
    return render(request, "billing/plans.html", {
        "agencies": agencies, "own": own, "partner": partner, "money": compute.money,
        "configured": stripe_api.configured(), "test_mode": stripe_api.test_mode(),
        "webhook_saved": bool(conf.get("STRIPE_WEBHOOK_SECRET")),
        "webhook_url": request.build_absolute_uri(reverse("billing:webhook")),
    })


@csrf_exempt
@require_POST
def webhook(request):
    """Stripe tells us when an invoice is sent, paid, fails or is voided. Signed; anything unsigned is refused."""
    try:
        stripe_api.verify_signature(request.body, request.headers.get("Stripe-Signature", ""),
                                    conf.get("STRIPE_WEBHOOK_SECRET") or "")
    except stripe_api.StripeError:
        return HttpResponseBadRequest("bad signature")
    try:
        event = json.loads(request.body)
    except ValueError:
        return HttpResponseBadRequest("bad json")
    result = service.apply_event(event)
    return HttpResponse(result, content_type="text/plain")
