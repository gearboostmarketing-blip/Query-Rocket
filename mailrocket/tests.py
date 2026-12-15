import hashlib
import hmac
import json
import time
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from core.crypto import encrypt
from core.models import Agency, AppSettings, Client, Site, SiteConnector
from data.ingest import find_or_create_person
from data.models import Collector

from . import doc as doc_mod, events, hooks, render, sending, ses
from .models import Automation, AutomationStep, Campaign, Design, Enrollment, Send, SendingDomain, Settings, Subscription

STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Mobile/15E148"


class FakeSES:
    def __init__(self):
        self.sent = []

    def send_email(self, **kw):
        self.sent.append(kw)
        return {"MessageId": f"m{len(self.sent)}"}

    def create_email_identity(self, **kw):
        return {"DkimAttributes": {"Tokens": ["t1", "t2", "t3"]}}

    def get_email_identity(self, **kw):
        return {"VerifiedForSendingStatus": True, "DkimAttributes": {"Status": "SUCCESS"}}


@override_settings(STORAGES=STATIC, AWS_ACCESS_KEY_ID="AKIA", AWS_SECRET_ACCESS_KEY="s", DOMAIN="hub.test")
class MailRocketTests(TestCase):
    def setUp(self):
        self.ses = FakeSES()
        ses._client = self.ses
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.gcm = Client.objects.create(name="God's Country Maples", agency=gb, areas=["seo", "data", "crm", "email"])
        self.site = Site.objects.create(name="GCM", url="https://godscountrymaples.com/", client=self.gcm)
        self.gcm.main_site = self.site
        self.gcm.save()
        Settings.objects.create(client=self.gcm, postal_address="10337 Route 104, Middleburg, PA")
        self.dom = SendingDomain.objects.create(client=self.gcm, domain="mail.godscountrymaples.com", status="verified", from_name="GCM")
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long", first_name="Jared")
        app = AppSettings.load()
        app.areas_live = ["seo", "local", "data", "crm", "email"]
        app.save()
        self.client.force_login(self.owner)

    def tearDown(self):
        ses._client = None

    def person(self, email, name="", subscribe=True):
        p = find_or_create_person(self.gcm, email=email, name=name)
        if subscribe:
            sending.subscribe(p, "test")
        return p

    def campaign(self, **kw):
        d = Design.objects.create(subject="Syrup season, {{first_name|friend}}", blocks=render.STARTER)
        return Campaign.objects.create(client=self.gcm, name="Dec", design=d, domain=self.dom, **kw)

    # ---------------------------------------------------------- rendering

    def test_render_has_footer_unsubscribe_and_merge_tags(self):
        d = Design(subject="Hi {{first_name|there}}", preheader="Fresh syrup", blocks=[
            {"type": "heading", "text": "Hello {{first_name|there}}"}, {"type": "text", "text": "**Bold** <script>x</script> [shop](https://shop.godscountrymaples.com)"},
            {"type": "button", "label": "Shop", "url": "javascript:alert(1)"}, {"type": "image", "src": "https://x.com/a.jpg", "alt": "Syrup"}])
        subject, html, text = render.render(d, {"first_name": ""}, "GCM", "10337 Route 104", "https://hub.test/e/u/tok/")
        self.assertEqual(subject, "Hi there")
        self.assertIn("Hello there", html)
        self.assertIn("<strong>Bold</strong>", html)
        self.assertNotIn("<script>", html)
        self.assertNotIn("javascript:", html, "unsafe links are dropped")
        self.assertIn("https://hub.test/e/u/tok/", html)
        self.assertIn("10337 Route 104", html)
        self.assertIn("Unsubscribe: https://hub.test/e/u/tok/", text)
        self.assertIn("<!doctype html>", html.lower())

    # ---------------------------------------------------------- who's on the list

    def test_only_opt_ins_join_the_list(self):
        SiteConnector.objects.create(site=self.site, secret_enc=encrypt("sec"), plugin_version="1.5.0", last_ok_at=timezone.now())
        Collector.objects.create(site=self.site, enabled=True)

        def collect(events_):
            body = json.dumps({"events": events_, "ua": UA}).encode()
            ts = str(int(time.time()))
            sig = hmac.new(b"sec", f"{ts}\n".encode() + hashlib.sha256(body).hexdigest().encode(), hashlib.sha256).hexdigest()
            self.client.post("/data/collect/", body, content_type="application/json", HTTP_X_QR_SITE=str(self.site.id),
                             HTTP_X_QR_TIMESTAMP=ts, HTTP_X_QR_SIGNATURE=sig)
        collect([{"k": "form", "v": "visitor0001", "u": "https://godscountrymaples.com/contact/", "p": {"form": "contact"}, "id": {"email": "a@example.com"}}])
        collect([{"k": "form", "v": "visitor0002", "u": "https://godscountrymaples.com/", "p": {"form": "newsletter"}, "id": {"email": "b@example.com"}}])
        collect([{"k": "form", "v": "visitor0003", "u": "https://godscountrymaples.com/contact/", "p": {"form": "contact", "optin": "1"}, "id": {"email": "c@example.com"}}])
        emails = sorted(s.person.email for s in Subscription.objects.all())
        self.assertEqual(emails, ["b@example.com", "c@example.com"])

    def test_unsubscribed_people_are_never_resubscribed(self):
        p = self.person("a@example.com")
        Subscription.objects.update(status="unsubscribed")
        sending.subscribe(p, "form newsletter")
        self.assertEqual(Subscription.objects.get().status, "unsubscribed")

    # ---------------------------------------------------------- sending

    def test_campaign_sends_once_to_subscribed_only(self):
        self.person("a@example.com", "Ann Lee")
        self.person("b@example.com")
        gone = self.person("c@example.com")
        Subscription.objects.filter(person=gone).update(status="bounced")
        self.person("d@example.com", subscribe=False)
        c = self.campaign()
        n, why = sending.send_campaign(c, "https://hub.test")
        self.assertEqual((n, why), (2, ""))
        self.assertEqual(sorted(m["Destination"]["ToAddresses"][0] for m in self.ses.sent), ["a@example.com", "b@example.com"])
        first = next(m for m in self.ses.sent if m["Destination"]["ToAddresses"] == ["a@example.com"])
        self.assertEqual(first["Content"]["Simple"]["Subject"]["Data"], "Syrup season, Ann")
        self.assertIn({"Name": "List-Unsubscribe-Post", "Value": "List-Unsubscribe=One-Click"}, first["Content"]["Simple"]["Headers"])
        self.assertTrue(first["FromEmailAddress"].endswith("<hello@mail.godscountrymaples.com>"))
        c.status = Campaign.SENDING
        c.save()
        self.assertEqual(sending.send_campaign(c, "https://hub.test")[0], 0, "resuming never re-sends")
        self.assertEqual(len(self.ses.sent), 2)

    def test_no_address_or_bad_list_means_no_sending(self):
        self.person("a@example.com")
        Settings.objects.filter(client=self.gcm).update(postal_address="")
        c = self.campaign()
        n, why = sending.send_campaign(c, "https://hub.test")
        self.assertEqual(n, 0)
        self.assertIn("postal address", why)
        Settings.objects.filter(client=self.gcm).update(postal_address="x")
        p = self.person("z@example.com")
        for i in range(250):
            Send.objects.create(client=self.gcm, person=p, sent_at=timezone.now(), bounced=i < 20)
        ok, why = sending.health(self.gcm)
        self.assertFalse(ok)
        self.assertIn("Paused automatically", why)

    def test_unsubscribe_link_and_one_click(self):
        p = self.person("a@example.com")
        sub = Subscription.objects.get(person=p)
        tok = sending.unsubscribe_token(sub)
        self.client.logout()
        self.assertContains(self.client.get(f"/e/u/{tok}/"), "Unsubscribe?")
        self.assertContains(self.client.post(f"/e/u/{tok}/", {"List-Unsubscribe": "One-Click"}), "unsubscribed")
        sub.refresh_from_db()
        self.assertEqual(sub.status, "unsubscribed")
        self.assertEqual(self.client.get("/e/u/forged/").status_code, 404)

    def test_bounces_and_complaints_suppress(self):
        p = self.person("a@example.com")
        s = Send.objects.create(client=self.gcm, person=p, message_id="m1", sent_at=timezone.now())
        events.apply({"eventType": "Open", "mail": {"messageId": "m1"}})
        events.apply({"eventType": "Bounce", "mail": {"messageId": "m1"}, "bounce": {"bounceType": "Permanent"}})
        s.refresh_from_db()
        self.assertTrue(s.bounced and s.opened_at)
        self.assertEqual(Subscription.objects.get(person=p).status, "bounced")

    def test_sns_messages_must_be_signed_by_amazon(self):
        self.assertFalse(events.verify({"SigningCertURL": "https://evil.example.com/cert.pem", "Type": "Notification"}))
        self.assertFalse(events.verify({"SigningCertURL": "http://sns.us-east-1.amazonaws.com/x.pem"}))
        r = self.client.post("/e/ses/events/", json.dumps({"Type": "Notification", "Message": "{}", "SigningCertURL": "https://evil.com/x.pem"}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 403)

    # ---------------------------------------------------------- automations

    def test_welcome_series_runs_on_schedule_and_stops_when_they_leave(self):
        a = Automation.objects.create(client=self.gcm, name="Welcome", trigger="signup", domain=self.dom, active=True)
        AutomationStep.objects.create(automation=a, order=0, wait_days=0, design=Design.objects.create(subject="Welcome", blocks=render.STARTER))
        AutomationStep.objects.create(automation=a, order=1, wait_days=3, design=Design.objects.create(subject="Our story", blocks=render.STARTER))
        p = self.person("a@example.com")
        hooks.enroll(p, "signup")
        self.assertEqual(hooks.process_due("https://hub.test"), 1)
        en = Enrollment.objects.get()
        self.assertEqual(en.next_step, 1)
        self.assertEqual(hooks.process_due("https://hub.test"), 0, "the second email waits 3 days")
        self.assertEqual(hooks.process_due("https://hub.test", now=timezone.now() + timedelta(days=3, minutes=1)), 1)
        en.refresh_from_db()
        self.assertIsNotNone(en.finished_at)
        p2 = self.person("b@example.com")
        hooks.enroll(p2, "signup")
        Subscription.objects.filter(person=p2).update(status="unsubscribed")
        self.assertEqual(hooks.process_due("https://hub.test"), 0)
        self.assertEqual(len(self.ses.sent), 2)

    def test_winning_a_lead_starts_its_automation(self):
        from crm import leads
        from crm.models import Lead
        a = Automation.objects.create(client=self.gcm, name="Thanks", trigger="won", domain=self.dom, active=True)
        AutomationStep.objects.create(automation=a, wait_days=1, design=Design.objects.create(subject="Thanks", blocks=render.STARTER))
        p = self.person("a@example.com")
        lead = Lead.objects.create(client=self.gcm, person=p, created_at=timezone.now())
        leads.set_stage(lead, Lead.WON, by=self.owner)
        self.assertTrue(Enrollment.objects.filter(automation=a, person=p).exists())

    # ---------------------------------------------------------- pages

    def test_editor_test_send_and_send(self):
        self.person("a@example.com")
        c = self.campaign()
        doc = {"rows": [{"layout": "1", "cols": [{"blocks": [{"type": "heading", "html": "Hi"}, {"type": "button", "label": "Go", "url": "https://gcm.test"}]}]}]}
        self.client.post(f"/email/campaigns/{c.id}/", {"subject": "Hello", "doc": json.dumps(doc)})
        c.design.refresh_from_db()
        self.assertEqual([b["type"] for b in doc_mod.blocks(c.design.doc)], ["heading", "button"])
        self.client.post(f"/email/campaigns/{c.id}/", {"do": "test", "test_to": "j@test.com, boss@test.com"})
        self.assertEqual([m["Destination"]["ToAddresses"] for m in self.ses.sent[-2:]], [["j@test.com"], ["boss@test.com"]])
        self.assertTrue(self.ses.sent[-1]["Content"]["Simple"]["Subject"]["Data"].startswith("[Test]"))
        with mock.patch("mailrocket.tasks.send_campaign_task.delay") as d:
            self.client.post(f"/email/campaigns/{c.id}/", {"do": "send"})
        c.refresh_from_db()
        self.assertEqual((c.status, c.approved_by), ("sending", self.owner))
        d.assert_called_once()

    def test_domains_setup_and_hub_numbers(self):
        r = self.client.post(f"/email/sites/{self.site.id}/setup/", {"do": "domain", "domain": "news.godscountrymaples.com"}, follow=True)
        self.assertContains(r, "t1._domainkey.news.godscountrymaples.com")
        from data import metrics
        from data.models import Metric
        p = self.person("a@example.com")
        Send.objects.create(client=self.gcm, person=p, sent_at=timezone.now() - timedelta(days=1), opened_at=timezone.now())
        metrics.rollup(self.gcm, timezone.localdate() - timedelta(days=1))
        self.assertEqual(Metric.objects.get(source="email", metric="sent").value, 1)
