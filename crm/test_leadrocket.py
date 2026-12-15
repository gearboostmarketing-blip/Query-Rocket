import json
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from core import areas
from core.models import Agency, AppSettings, Client, ClientAccess, Site
from data.ingest import find_or_create_person

from . import alerts, leads, messaging
from .models import Activity, AlertSettings, Lead, PhoneSettings, SavedReply, TrackingNumber

STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


class FakeSES:
    def __init__(self):
        self.sent = []

    def send_email(self, **kw):
        self.sent.append(kw)
        return {"MessageId": "m1"}


@override_settings(STORAGES=STATIC, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", DOMAIN="hub.test",
                   CELERY_TASK_ALWAYS_EAGER=True, AWS_ACCESS_KEY_ID="AKIA", AWS_SECRET_ACCESS_KEY="s",
                   TWILIO_ACCOUNT_SID="AC" + "1" * 32, TWILIO_AUTH_TOKEN="t")
class LeadRocketPlusTests(TestCase):
    def setUp(self):
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.joe = Client.objects.create(name="Joe's Auto", agency=gb, areas=["seo", "crm", "email"])
        self.site = Site.objects.create(name="Joe's", url="https://joesauto.com/", client=self.joe)
        self.joe.main_site = self.site
        self.joe.save()
        app = AppSettings.load()
        app.areas_live = ["seo", "crm", "email"]
        app.save()
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long", first_name="Jared")
        self.client.force_login(self.owner)
        PhoneSettings.objects.create(client=self.joe, texting_registered=True, forward_to="+15705550100")
        TrackingNumber.objects.create(client=self.joe, number="+15705550199", source="organic")
        self.p = find_or_create_person(self.joe, email="mary@x.test", phone="+15705551234", name="Mary Smith")

    def test_a_new_lead_alerts_once_by_email_and_text(self):
        AlertSettings.objects.create(client=self.joe, emails=["owner@joesauto.com"], texts=["+15705550100"])
        u = User.objects.create_user("joe", "desk@joesauto.com", "pw-12345-long")
        ClientAccess.objects.create(user=u, client=self.joe)
        from django.core.mail import get_connection
        with mock.patch("crm.twilio.send_text") as txt, mock.patch("core.conf.email_configured", return_value=True), \
                mock.patch("core.conf.mail_connection", side_effect=lambda: get_connection()), self.captureOnCommitCallbacks(execute=True):
            lead, made = leads.ensure_lead(self.p, "form", summary="Brakes squeal")
        self.assertTrue(made)
        self.assertEqual(sorted(mail.outbox[0].to), ["desk@joesauto.com", "owner@joesauto.com"])
        self.assertIn("Brakes squeal", mail.outbox[0].body)
        self.assertIn(f"/my/leads/{lead.id}/", mail.outbox[0].body)
        txt.assert_called_once()
        self.assertEqual(alerts.send_lead_alert(lead.id), 0, "never twice")
        with self.captureOnCommitCallbacks(execute=True):
            again, made = leads.ensure_lead(self.p, "form", summary="Still squealing")
        self.assertFalse(made)
        self.assertEqual(len(mail.outbox), 1)

    def test_text_and_email_from_the_lead_page(self):
        lead, _ = leads.ensure_lead(self.p, "form")
        SavedReply.objects.create(client=self.joe, title="First", body="Hi {first_name}, thanks!")
        with mock.patch("crm.twilio.send_text") as txt:
            self.client.post(f"/crm/leads/{lead.id}/", {"do": "text", "body": "Hi {first_name}, when works for {business}?"})
        txt.assert_called_once_with("+15705550199", "+15705551234", "Hi Mary, when works for Joe's Auto?")
        lead.refresh_from_db()
        self.assertEqual(lead.stage, Lead.CONTACTED)
        self.assertIsNotNone(lead.first_response_at)
        from mailrocket import ses
        from mailrocket.models import SendingDomain
        SendingDomain.objects.create(client=self.joe, domain="mail.joesauto.com", status="verified", reply_to="joe@joesauto.com")
        fake = FakeSES()
        ses._client = fake
        try:
            self.client.post(f"/crm/leads/{lead.id}/", {"do": "email", "subject": "Your brakes", "body": "Hi {first_name},\n\nTuesday at 9?"})
        finally:
            ses._client = None
        m = fake.sent[0]
        self.assertEqual((m["Destination"]["ToAddresses"], m["ReplyToAddresses"]), (["mary@x.test"], ["joe@joesauto.com"]))
        self.assertIn("Jared at Joe's Auto", m["FromEmailAddress"])
        self.assertNotIn("Unsubscribe", m["Content"]["Simple"]["Body"]["Text"]["Data"])
        page = self.client.get(f"/crm/leads/{lead.id}/")
        self.assertContains(page, "Hi Mary, when works for Joe&#x27;s Auto?")
        self.assertContains(page, "Saved replies")

    def test_board_moves_and_asks_why_when_lost(self):
        lead, _ = leads.ensure_lead(self.p, "form")
        url = f"/crm/leads/{lead.id}/move/"
        r = self.client.post(url, json.dumps({"stage": "won", "value": "$1,250"}), content_type="application/json")
        lead.refresh_from_db()
        self.assertEqual((lead.stage, lead.value_cents), ("won", 125000))
        lead2, _ = leads.ensure_lead(find_or_create_person(self.joe, email="b@x.test", name="Bob"), "form")
        r = self.client.post(f"/crm/leads/{lead2.id}/move/", json.dumps({"stage": "lost"}), content_type="application/json")
        self.assertEqual(r.status_code, 409)
        self.client.post(f"/crm/leads/{lead2.id}/move/", json.dumps({"stage": "lost", "lost_reason": "price"}), content_type="application/json")
        lead2.refresh_from_db()
        self.assertEqual((lead2.stage, lead2.lost_reason), ("lost", "price"))

    def test_cant_text_without_setup(self):
        PhoneSettings.objects.filter(client=self.joe).update(texting_registered=False)
        lead, _ = leads.ensure_lead(self.p, "form")
        with self.assertRaises(messaging.CantSend):
            messaging.send_text(lead, "hi")

    def test_settings_save_alerts_and_replies(self):
        self.client.post(f"/crm/sites/{self.site.id}/setup/", {"do": "alerts", "emails": "a@x.test, nope, b@x.test", "texts": "570 555 0100", "portal_users": "1"})
        al = AlertSettings.objects.get(client=self.joe)
        self.assertEqual((al.emails, al.texts, al.portal_users), (["a@x.test", "b@x.test"], ["+15705550100"], True))
        self.client.post(f"/crm/sites/{self.site.id}/setup/", {"do": "reply_add", "title": "First", "body": "Hi"})
        self.assertEqual(SavedReply.objects.get().client, self.joe)
