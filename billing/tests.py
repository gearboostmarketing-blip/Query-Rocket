import hashlib
import hmac
import json
import time
from datetime import date
from urllib.parse import parse_qs

import httpx
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from core.models import Agency, Client, Site

from . import compute, service, stripe_api
from .models import AgencyBilling, ClientBilling, Invoice, StripeEvent

DEC = date(2026, 12, 1)


def ready(client, month, user, done=4, total=4, close=True):
    """Give a client a checklist for the month with `done` of `total` tasks ticked, closed out if `close`."""
    from django.utils import timezone

    from core import checklists
    from core.models import ChecklistEntry, MonthCloseout, SiteChecklist
    site = client.main
    cl, _ = SiteChecklist.objects.get_or_create(site=site, month=month)
    cl.entries.all().delete()
    for i in range(total):
        ChecklistEntry.objects.create(checklist=cl, title=f"Task {i}", done_at=timezone.now() if i < done else None)
    MonthCloseout.objects.filter(client=client, month=month).delete()
    if close:
        checklists.close_out(client, month, user)


class FakeStripe:
    """Records every call; fails on demand; honours idempotency keys like Stripe does."""

    def __init__(self):
        self.calls, self.seen, self.n, self.fail_on = [], {}, 0, None

    def __call__(self, request):
        path = request.url.path.removeprefix("/v1")
        data = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        key = request.headers.get("Idempotency-Key")
        if key and key in self.seen:
            return httpx.Response(200, json=self.seen[key])
        if self.fail_on and self.fail_on(request.method, path, data):
            self.fail_on = None
            return httpx.Response(500, json={"error": {"message": "Stripe hiccup"}})
        self.calls.append((request.method, path, data))
        self.n += 1
        if path == "/customers":
            body = {"id": f"cus_{self.n}"}
        elif path == "/invoices":
            body = {"id": f"in_{self.n}", "object": "invoice", "status": "draft"}
        elif path == "/invoiceitems":
            body = {"id": f"ii_{self.n}"}
        elif path.endswith("/finalize") or path.endswith("/send"):
            body = {"id": path.split("/")[2], "object": "invoice", "status": "open", "number": "GB-0001",
                    "hosted_invoice_url": "https://invoice.stripe.com/i/test"}
        elif path.endswith("/void"):
            body = {"id": path.split("/")[2], "status": "void"}
        elif request.method == "DELETE":
            body = {"deleted": True}
        else:
            body = {}
        if key:
            self.seen[key] = body
        return httpx.Response(200, json=body)

    def count(self, path):
        return sum(1 for _, p, _ in self.calls if p == path)


@override_settings(STRIPE_SECRET_KEY="sk_test_123", STRIPE_WEBHOOK_SECRET="whsec_test",
                   STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                             "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
class BillingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.stripe = FakeStripe()
        stripe_api.TRANSPORT = httpx.MockTransport(self.stripe)
        self.gb, _ = Agency.objects.get_or_create(name="GearBoost Marketing")
        self.cc, _ = Agency.objects.get_or_create(name="Cache Copy & SEO")
        AgencyBilling.objects.update_or_create(agency=self.gb, defaults={"mode": "own"})
        AgencyBilling.objects.update_or_create(agency=self.cc, defaults={"mode": "partner", "bill_email": "ap@cachecopy.test"})
        # GCM: one client, two sites, billed through Cache Copy (partner).
        self.gcm = Client.objects.create(name="God's Country Maples", agency=self.cc)
        self.main = Site.objects.create(name="GCM", url="https://godscountrymaples.com/", client=self.gcm, seo_tier="growth")
        Site.objects.create(name="GCM shop", url="https://shop.godscountrymaples.com/", client=self.gcm, seo_tier="growth")
        # A direct GearBoost client.
        self.joe = Client.objects.create(name="Joe's Auto", agency=self.gb)
        Site.objects.create(name="Joe", url="https://joesauto.test/", client=self.joe)
        ClientBilling.objects.create(client=self.joe, price_cents=45000, bill_email="joe@joesauto.test")
        self.owner = User.objects.create_superuser("jared", "j@gb.test", "pw-123456789")
        ready(self.gcm, DEC, self.owner)
        ready(self.joe, DEC, self.owner)

    def tearDown(self):
        stripe_api.TRANSPORT = None

    def payer(self, key, month=DEC):
        return next(p for p in compute.payers(month) if p.key == key)

    # ---------------------------------------------------------- what's owed

    def test_partner_agency_gets_one_wholesale_invoice_with_extra_site(self):
        p = self.payer(f"a{self.cc.id}")
        self.assertEqual(p.name, "Cache Copy & SEO")
        self.assertEqual([l["cents"] for l in p.lines], [8500, 3500])  # Growth wholesale + shop site
        self.assertIn("extra site shop.godscountrymaples.com", p.lines[1]["description"])
        self.assertTrue(p.billable)

    def test_direct_client_price_and_extra_sites(self):
        Site.objects.create(name="Joe 2", url="https://joes-tires.test/", client=self.joe)
        p = self.payer(f"c{self.joe.id}")
        self.assertEqual(p.total_cents, 45000 + 3500)
        self.assertEqual(p.lines[1]["description"], "Extra site: joes-tires.test")

    def test_reasons_a_client_is_not_billed(self):
        sam = Client.objects.create(name="Sam's", agency=self.gb)
        Site.objects.create(name="Sam", url="https://sams.test/", client=sam)
        self.assertEqual(self.payer(f"c{sam.id}").skip, "No price set")
        cb = ClientBilling.objects.create(client=sam, price_cents=30000)
        self.assertEqual(self.payer(f"c{sam.id}").skip, "Add a billing email")
        cb.bill_email, cb.paused = "sam@sams.test", True
        cb.save()
        self.assertEqual(self.payer(f"c{sam.id}").skip, "Paused")
        cb.paused, cb.starts_on = False, date(2027, 2, 1)
        cb.save()
        self.assertEqual(self.payer(f"c{sam.id}").skip, "Starts February 2027")
        self.assertIn("not closed out", self.payer(f"c{sam.id}", date(2027, 2, 1)).skip)
        ready(sam, date(2027, 2, 1), self.owner)
        self.assertTrue(self.payer(f"c{sam.id}", date(2027, 2, 1)).billable)

    def test_partner_without_email_is_held(self):
        AgencyBilling.objects.filter(agency=self.cc).update(bill_email="")
        self.assertIn("billing email", self.payer(f"a{self.cc.id}").skip)

    def test_months_not_closed_out_or_under_75_percent_are_not_billed(self):
        ready(self.joe, DEC, self.owner, close=False)
        p = self.payer(f"c{self.joe.id}")
        self.assertIn("not closed out", p.skip)
        self.assertTrue(p.can_override)
        ready(self.joe, DEC, self.owner, done=2, total=4)  # 50%
        self.assertEqual(self.payer(f"c{self.joe.id}").skip, "Only 50% done (needs 75%)")
        ready(self.joe, DEC, self.owner, done=3, total=4)  # 75%
        self.assertTrue(self.payer(f"c{self.joe.id}").billable)

    def test_wholesale_holds_clients_that_arent_ready_and_cant_be_overridden(self):
        sam = Client.objects.create(name="Sam's Bakery", agency=self.cc)
        Site.objects.create(name="Sam", url="https://sams.test/", client=sam, seo_tier="essentials")
        ready(sam, DEC, self.owner, done=1, total=4)
        p = self.payer(f"a{self.cc.id}")
        self.assertEqual(p.clients, ["God's Country Maples"])
        self.assertEqual(p.held, [("Sam's Bakery", "Only 25% done (needs 75%)")])
        self.assertEqual(p.total_cents, 12000)
        self.client.force_login(self.owner)
        r = self.client.post(reverse("billing:home"), {"do": "bill_anyway", "client": sam.id, "month": "2026-12"}, follow=True)
        self.assertContains(r, "only billed once")
        self.assertNotIn("Sam's Bakery", self.payer(f"a{self.cc.id}").clients)
        ready(self.gcm, DEC, self.owner, close=False)
        ready(sam, DEC, self.owner, close=False)
        self.assertEqual(self.payer(f"a{self.cc.id}").skip, "No clients ready to bill yet")

    def test_owner_can_bill_a_direct_client_anyway(self):
        ready(self.joe, DEC, self.owner, done=1, total=4)
        self.client.force_login(self.owner)
        self.client.post(reverse("billing:home"), {"do": "bill_anyway", "client": self.joe.id, "month": "2026-12"})
        self.assertTrue(self.payer(f"c{self.joe.id}").billable)

    def test_billing_opens_on_last_month(self):
        from datetime import timedelta
        self.client.force_login(self.owner)
        r = self.client.get(reverse("billing:home"))
        last = (date.today().replace(day=1) - timedelta(days=1))
        self.assertEqual(r.context["month"], last.replace(day=1))

    # ---------------------------------------------------------- Stripe

    def test_create_drafts_once_even_when_pressed_twice(self):
        made, problems = service.create_drafts(DEC, "jared")
        self.assertEqual((made, problems), (2, []))
        self.assertEqual(self.stripe.count("/customers"), 2)
        self.assertEqual(self.stripe.count("/invoices"), 2)
        self.assertEqual(self.stripe.count("/invoiceitems"), 3)
        made, _ = service.create_drafts(DEC, "jared")
        self.assertEqual(made, 0)
        self.assertEqual(self.stripe.count("/invoices"), 2)
        inv = Invoice.objects.get(agency=self.cc)
        self.assertEqual(inv.total_cents, 12000)
        create = next(d for m, p, d in self.stripe.calls if p == "/invoices" and d["metadata[qr_invoice]"] == str(inv.id))
        self.assertEqual(create["collection_method"], "send_invoice")
        self.assertEqual(create["auto_advance"], "false")

    def test_failure_midway_resumes_without_duplicates(self):
        self.stripe.fail_on = lambda m, p, d: p == "/invoiceitems" and "extra site" in d.get("description", "")
        made, problems = service.create_drafts(DEC, "jared")
        self.assertEqual(made, 1)
        self.assertIn("Stripe hiccup", problems[0])
        inv = Invoice.objects.get(agency=self.cc)
        self.assertEqual((inv.lines_added, bool(inv.error)), (1, True))
        made, problems = service.create_drafts(DEC, "jared")
        self.assertEqual((made, problems), (1, []))
        inv.refresh_from_db()
        self.assertEqual((inv.lines_added, inv.error), (2, ""))
        self.assertEqual(self.stripe.count("/invoiceitems"), 3)  # 2 for Cache Copy, 1 for Joe; none repeated
        self.assertEqual(self.stripe.count("/invoices"), 2)

    def test_send_and_webhook_paid(self):
        service.create_drafts(DEC, "jared")
        inv = Invoice.objects.get(client=self.joe)
        self.assertEqual(service.send(inv), "")
        inv.refresh_from_db()
        self.assertEqual((inv.status, inv.number), (Invoice.OPEN, "GB-0001"))
        self.assertTrue(inv.hosted_url)
        self.assertIn("already sent", service.send(inv))
        r = self.hook({"id": "evt_1", "type": "invoice.paid", "data": {"object": {"object": "invoice", "id": inv.stripe_invoice_id}}})
        self.assertEqual(r.status_code, 200)
        inv.refresh_from_db()
        self.assertEqual(inv.status, Invoice.PAID)
        self.assertIsNotNone(inv.paid_at)
        # A late "finalized" event doesn't drag it back; a repeat is ignored.
        self.hook({"id": "evt_2", "type": "invoice.finalized", "data": {"object": {"object": "invoice", "id": inv.stripe_invoice_id}}})
        r = self.hook({"id": "evt_1", "type": "invoice.paid", "data": {"object": {"object": "invoice", "id": inv.stripe_invoice_id}}})
        self.assertEqual(r.content, b"duplicate")
        inv.refresh_from_db()
        self.assertEqual(inv.status, Invoice.PAID)
        self.assertEqual(StripeEvent.objects.count(), 2)

    def test_failed_payment_then_paid(self):
        service.create_drafts(DEC, "jared")
        inv = Invoice.objects.get(client=self.joe)
        service.send(inv)
        obj = {"object": "invoice", "id": inv.stripe_invoice_id}
        self.hook({"id": "e1", "type": "invoice.payment_failed", "data": {"object": obj}})
        inv.refresh_from_db()
        self.assertEqual(inv.status, Invoice.FAILED)
        self.hook({"id": "e2", "type": "invoice.paid", "data": {"object": obj}})
        inv.refresh_from_db()
        self.assertEqual(inv.status, Invoice.PAID)

    def test_webhook_refuses_bad_signatures(self):
        body = json.dumps({"id": "evt_x", "type": "invoice.paid"}).encode()
        r = self.client.post(reverse("billing:webhook"), body, content_type="application/json", HTTP_STRIPE_SIGNATURE="t=1,v1=nope")
        self.assertEqual(r.status_code, 400)
        old = int(time.time()) - 3600
        sig = hmac.new(b"whsec_test", f"{old}.".encode() + body, hashlib.sha256).hexdigest()
        r = self.client.post(reverse("billing:webhook"), body, content_type="application/json", HTTP_STRIPE_SIGNATURE=f"t={old},v1={sig}")
        self.assertEqual(r.status_code, 400)
        self.assertFalse(StripeEvent.objects.exists())

    def test_discard_and_void(self):
        service.create_drafts(DEC, "jared")
        inv = Invoice.objects.get(client=self.joe)
        self.assertEqual(service.discard(inv), "")
        self.assertFalse(Invoice.objects.filter(client=self.joe).exists())
        self.assertEqual(self.stripe.calls[-1][0], "DELETE")
        service.create_drafts(DEC, "jared", only=f"c{self.joe.id}")
        inv = Invoice.objects.get(client=self.joe)
        self.assertIn("Only sent", service.void(inv))
        service.send(inv)
        self.assertEqual(service.void(inv), "")
        inv.refresh_from_db()
        self.assertEqual(inv.status, Invoice.VOID)

    def test_nothing_happens_without_a_key(self):
        with override_settings(STRIPE_SECRET_KEY=""):
            made, problems = service.create_drafts(DEC, "jared")
        self.assertEqual(made, 0)
        self.assertIn("isn't connected", problems[0])
        self.assertEqual(self.stripe.calls, [])

    def hook(self, event):
        body = json.dumps(event).encode()
        t = int(time.time())
        sig = hmac.new(b"whsec_test", f"{t}.".encode() + body, hashlib.sha256).hexdigest()
        return self.client.post(reverse("billing:webhook"), body, content_type="application/json",
                                HTTP_STRIPE_SIGNATURE=f"t={t},v1={sig}")

    # ---------------------------------------------------------- pages

    def test_only_owners_see_billing(self):
        staff = User.objects.create_user("tristan", "t@gb.test", "pw-123456789", is_staff=True)
        self.client.force_login(staff)
        for name in ("billing:home", "billing:plans"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 302)
        self.client.force_login(self.owner)
        r = self.client.get(reverse("billing:home") + "?month=2026-12")
        self.assertContains(r, "Cache Copy &amp; SEO")
        self.assertContains(r, "$120.00")
        self.assertContains(r, "test mode")
        self.assertContains(self.client.get(reverse("billing:plans")), "Joe&#x27;s Auto")

    def test_page_buttons_create_and_send(self):
        self.client.force_login(self.owner)
        self.client.post(reverse("billing:home"), {"do": "create", "month": "2026-12"})
        self.assertEqual(Invoice.objects.filter(month=DEC).count(), 2)
        r = self.client.post(reverse("billing:home"), {"do": "send_all", "month": "2026-12"}, follow=True)
        self.assertContains(r, "Sent 2 invoices")
        self.assertEqual(Invoice.objects.filter(status=Invoice.OPEN).count(), 2)

    def test_setting_prices_by_hand(self):
        self.client.force_login(self.owner)
        r = self.client.post(reverse("billing:plans"), {"do": "client", "client": self.joe.id, "price": "$1,250.50",
                                                         "extra": "35", "email": "joe@joesauto.test", "starts": "2027-01"})
        self.assertEqual(r.status_code, 302)
        cb = ClientBilling.objects.get(client=self.joe)
        self.assertEqual((cb.price_cents, cb.starts_on), (125050, date(2027, 1, 1)))
        self.client.post(reverse("billing:plans"), {"do": "client", "client": self.joe.id, "price": "lots", "extra": "35"})
        cb.refresh_from_db()
        self.assertEqual(cb.price_cents, 125050)
        self.client.post(reverse("billing:plans"), {"do": "agency", "agency": self.cc.id, "mode": "partner",
                                                     "ess": "80", "gro": "90", "aut": "130", "extra": "30", "email": "ap@cc.test"})
        ab = AgencyBilling.objects.get(agency=self.cc)
        self.assertEqual((ab.rate_growth_cents, ab.extra_site_cents), (9000, 3000))
        self.assertEqual(self.payer(f"a{self.cc.id}").total_cents, 12000)

    def test_stripe_keys_saved_encrypted(self):
        from core.models import AppSettings
        self.client.force_login(self.owner)
        r = self.client.post(reverse("billing:plans"), {"do": "stripe", "secret": "pk_live_wrong"}, follow=True)
        self.assertContains(r, "doesn&#x27;t look like")
        self.client.post(reverse("billing:plans"), {"do": "stripe", "secret": "sk_test_abc", "webhook": "whsec_abc"})
        app = AppSettings.load()
        self.assertTrue(app.stripe_key_enc)
        self.assertNotIn("sk_test_abc", app.stripe_key_enc)
