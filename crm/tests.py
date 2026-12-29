import base64
import hashlib
import hmac
import json
import time
from unittest import mock
from urllib.parse import parse_qs

import httpx
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from core import areas
from core.crypto import encrypt
from core.models import Agency, AppSettings, Client, Site, SiteConnector
from data.models import Collector, Person

from . import leads, twilio
from .models import Activity, Call, Lead, PhoneSettings, TrackingNumber

SECRET = "plugin-secret-123"
TOKEN = "twilio-token"
UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Mobile/15E148"
STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


class FakeTwilio:
    def __init__(self):
        self.calls = []

    def __call__(self, request):
        data = {k: v[0] for k, v in parse_qs(request.content.decode()).items()} if request.content else {}
        self.calls.append((request.method, request.url.path, data))
        p = request.url.path
        if p.endswith("/Local.json"):
            return httpx.Response(200, json={"available_phone_numbers": [
                {"phone_number": "+15705550199", "friendly_name": "(570) 555-0199", "locality": "Middleburg", "region": "PA"}]})
        if p.endswith("/IncomingPhoneNumbers.json"):
            return httpx.Response(201, json={"sid": "PN" + "1" * 32, "phone_number": data.get("PhoneNumber")})
        if p.endswith("/Messages.json"):
            return httpx.Response(201, json={"sid": "SM1"})
        if p.endswith(".mp3"):
            return httpx.Response(200, content=b"ID3audio")
        return httpx.Response(200, json={})


@override_settings(STORAGES=STATIC, TWILIO_ACCOUNT_SID="AC" + "0" * 32, TWILIO_AUTH_TOKEN=TOKEN)
class LeadRocketTests(TestCase):
    def setUp(self):
        cache.clear()
        self.tw = FakeTwilio()
        twilio.TRANSPORT = httpx.MockTransport(self.tw)
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.joe = Client.objects.create(name="Joe's Auto", agency=gb, areas=["seo", "local", "data", "crm"])
        self.site = Site.objects.create(name="Joe's Auto", url="https://joesauto.com/", client=self.joe)
        self.joe.main_site = self.site
        self.joe.save()
        SiteConnector.objects.create(site=self.site, secret_enc=encrypt(SECRET), plugin_version="1.4.0", last_ok_at=timezone.now())
        Collector.objects.create(site=self.site, enabled=True)
        PhoneSettings.objects.create(client=self.joe, forward_to="+15705550100", business_number="+15705550100")
        self.tn = TrackingNumber.objects.create(client=self.joe, number="+15705550111", source="organic")
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")
        app = AppSettings.load()
        app.areas_live = ["seo", "local", "data", "crm"]
        app.save()

    def tearDown(self):
        twilio.TRANSPORT = None

    # ---------------------------------------------------------- helpers

    def collect(self, events, server=False):
        body = json.dumps({"events": events, "ua": UA, "server": server}).encode()
        ts = str(int(time.time()))
        sig = hmac.new(SECRET.encode(), f"{ts}\n".encode() + hashlib.sha256(body).hexdigest().encode(), hashlib.sha256).hexdigest()
        return self.client.post("/data/collect/", body, content_type="application/json",
                                HTTP_X_QR_SITE=str(self.site.id), HTTP_X_QR_TIMESTAMP=ts, HTTP_X_QR_SIGNATURE=sig)

    def twilio_post(self, path, params, sign=True):
        url = "http://testserver" + path
        sig = ""
        if sign:
            data = url + "".join(f"{k}{v}" for k, v in sorted(params.items()))
            sig = base64.b64encode(hmac.new(TOKEN.encode(), data.encode(), hashlib.sha1).digest()).decode()
        return self.client.post(path, params, HTTP_X_TWILIO_SIGNATURE=sig)

    def form(self, vid="visitor0001", email="mary@example.com", message="Need brakes looked at this week"):
        return self.collect([
            {"k": "pageview", "v": vid, "s": "s1", "u": "https://joesauto.com/brakes/", "r": "https://www.google.com/"},
            {"k": "form", "v": vid, "s": "s1", "u": "https://joesauto.com/contact/",
             "id": {"email": email, "name": "Mary", "phone": "570-555-0123", "message": message}}])

    # ---------------------------------------------------------- leads create themselves

    def test_a_form_becomes_a_lead_with_a_briefing(self):
        self.form()
        lead = Lead.objects.get()
        self.assertEqual((lead.stage, lead.came_by, lead.medium, lead.source), ("new", "form", "organic", "google"))
        self.assertEqual(lead.summary, "Need brakes looked at this week")
        brief = " ".join(leads.briefing(lead))
        self.assertIn("Search (google)", brief)
        self.assertIn("/brakes/", brief)
        self.form(message="Also an oil change")
        self.assertEqual(Lead.objects.count(), 1, "one open lead per person")
        self.assertEqual(Activity.objects.filter(kind=Activity.FORM).count(), 2)

    def test_no_crm_in_plan_means_no_leads(self):
        self.joe.areas = ["seo", "data"]
        self.joe.save()
        self.form()
        self.assertTrue(Person.objects.exists())
        self.assertFalse(Lead.objects.exists())

    def test_an_order_is_a_won_lead(self):
        self.collect([{"k": "order", "v": "visitor0009", "u": "https://joesauto.com/checkout/", "val": "120.50",
                       "id": {"email": "buyer@example.com"}, "p": {"order": "77"}}], server=True)
        lead = Lead.objects.get()
        self.assertEqual((lead.stage, lead.value_cents, lead.came_by), ("won", 12050, "order"))
        self.assertIsNotNone(lead.closed_at)

    # ---------------------------------------------------------- working leads

    def test_today_reply_and_pipeline_numbers(self):
        self.form()
        lead = Lead.objects.get()
        self.client.force_login(self.owner)
        r = self.client.get("/crm/today/")
        self.assertContains(r, "Reply: new lead waiting")
        self.assertContains(r, "1 new lead waiting")
        self.client.post(f"/crm/leads/{lead.id}/", {"do": "log", "kind": "call_out", "body": "Booked Thursday 9am"})
        lead.refresh_from_db()
        self.assertEqual(lead.stage, "contacted")
        self.assertIsNotNone(lead.first_response_at)
        self.assertNotContains(self.client.get("/crm/today/"), "Reply: new lead waiting")
        self.client.post(f"/crm/leads/{lead.id}/", {"do": "stage", "stage": "won", "value": "$640"})
        lead.refresh_from_db()
        self.assertEqual((lead.stage, lead.value_cents), ("won", 64000))
        r = self.client.get(f"/crm/sites/{self.site.id}/pipeline/")
        self.assertContains(r, "$640.00")
        self.assertContains(r, "Search 1")
        page = self.client.get(f"/crm/leads/{lead.id}/").content.decode()
        self.assertIn("Booked Thursday 9am", page)
        self.assertIn("Visited the site", page)

    def test_follow_ups_and_tasks_show_on_today(self):
        self.form()
        lead = Lead.objects.get()
        self.client.force_login(self.owner)
        leads.set_stage(lead, Lead.QUOTED, by=self.owner)
        Activity.objects.update(at=timezone.now() - timezone.timedelta(days=5))
        self.assertIn("Follow up on the quote", leads.next_action(lead))
        self.client.post(f"/crm/leads/{lead.id}/", {"do": "task", "title": "Order the pads", "due": ""})
        self.assertContains(self.client.get("/crm/today/"), "Order the pads")

    def test_people_without_crm_access_are_kept_out(self):
        tristan = User.objects.create_user("tristan", "t@test.com", "pw-12345-long", is_staff=True)
        areas.set_user_areas(tristan, ["seo"])
        self.client.force_login(tristan)
        self.assertEqual(self.client.get("/crm/today/").status_code, 403)
        self.assertEqual(self.client.get("/crm/board/").status_code, 403)
        self.assertEqual(self.client.get("/crm/contacts/").status_code, 403)
        self.assertEqual(self.client.post("/crm/contacts/take/").status_code, 403)
        self.assertNotContains(self.client.get("/seo/"), 'href="/crm/')
        self.assertNotContains(self.client.get("/"), "waiting for a reply")

    # ---------------------------------------------------------- calls

    def test_calls_need_twilios_signature(self):
        r = self.twilio_post("/crm/twilio/voice/", {"To": "+15705550111", "From": "+15705550123", "CallSid": "CA1"}, sign=False)
        self.assertEqual(r.status_code, 403)
        self.assertFalse(Call.objects.exists())

    def test_a_call_forwards_records_and_becomes_a_lead(self):
        r = self.twilio_post("/crm/twilio/voice/", {"To": "+15705550111", "From": "(570) 555-0123", "CallSid": "CA1"})
        xml = r.content.decode()
        self.assertIn("<Number>+15705550100</Number>", xml)
        self.assertIn("may be recorded", xml)
        self.assertIn('record="record-from-answer-dual"', xml)
        call = Call.objects.get()
        self.assertTrue(call.first_time)
        self.assertEqual(call.lead.medium, "organic")
        self.assertEqual(call.person.phone, "5705550123")
        r = self.twilio_post("/crm/twilio/dial/", {"CallSid": "CA1", "DialCallStatus": "completed", "DialCallDuration": "95"})
        call.refresh_from_db()
        self.assertEqual((call.status, call.seconds), ("answered", 95))
        self.assertIsNotNone(call.lead.first_response_at, "talking to them counts as answering")
        self.twilio_post("/crm/twilio/recording/", {"CallSid": "CA1", "RecordingSid": "RE" + "a" * 32, "RecordingDuration": "90"})
        call.refresh_from_db()
        self.client.force_login(self.owner)
        r = self.client.get(f"/crm/calls/{call.id}/recording/")
        self.assertEqual((r.status_code, r.content), (200, b"ID3audio"))
        # The same caller again is not "first time", and joins the same open lead.
        self.twilio_post("/crm/twilio/voice/", {"To": "+15705550111", "From": "+15705550123", "CallSid": "CA2"})
        c2 = Call.objects.get(call_sid="CA2")
        self.assertFalse(c2.first_time)
        self.assertEqual(c2.lead_id, call.lead_id)

    def test_missed_call_gets_voicemail_and_a_text_only_when_registered(self):
        ps = PhoneSettings.objects.get(client=self.joe)
        ps.text_back = True
        ps.save()
        self.twilio_post("/crm/twilio/voice/", {"To": "+15705550111", "From": "+15705550123", "CallSid": "CA1"})
        r = self.twilio_post("/crm/twilio/dial/", {"CallSid": "CA1", "DialCallStatus": "no-answer"})
        self.assertIn("<Record", r.content.decode())
        self.assertFalse(any(p.endswith("/Messages.json") for _, p, _ in self.tw.calls), "not registered: no text")
        lead = Lead.objects.get()
        self.assertEqual(leads.next_action(lead), "Call back: they called and nobody answered")
        ps.texting_registered = True
        ps.save()
        self.twilio_post("/crm/twilio/voice/", {"To": "+15705550111", "From": "+15705550123", "CallSid": "CA2"})
        self.twilio_post("/crm/twilio/dial/", {"CallSid": "CA2", "DialCallStatus": "busy"})
        sent = [d for _, p, d in self.tw.calls if p.endswith("/Messages.json")]
        self.assertEqual(len(sent), 1)
        self.assertEqual((sent[0]["From"], sent[0]["To"]), ("+15705550111", "+15705550123"))

    def test_inbound_text_is_logged(self):
        self.twilio_post("/crm/twilio/sms/", {"To": "+15705550111", "From": "+15705550123", "Body": "Do you do tires?"})
        self.assertTrue(Activity.objects.filter(kind=Activity.TEXT, body__contains="Do you do tires?").exists())
        self.assertEqual(Lead.objects.get().summary, "Do you do tires?")

    def test_buying_a_number_points_it_here_and_updates_the_site(self):
        self.client.force_login(self.owner)
        r = self.client.post(f"/crm/sites/{self.site.id}/setup/", {"do": "search", "area_code": "570"})
        self.assertContains(r, "(570) 555-0199")
        with mock.patch("core.connector.call") as push:
            r = self.client.post(f"/crm/sites/{self.site.id}/setup/", {"do": "buy", "number": "+15705550199", "source": "ai"}, follow=True)
        self.assertContains(r, "Bought (570) 555-0199 for AI answers")
        bought = next(d for m, p, d in self.tw.calls if p.endswith("/IncomingPhoneNumbers.json"))
        self.assertTrue(bought["VoiceUrl"].endswith("/crm/twilio/voice/"))
        sent = push.call_args[0][3]
        self.assertEqual(sent["numbers"], {"organic": "+15705550111", "ai": "+15705550199"})
        self.assertEqual(sent["business"], "+15705550100")
        staff = User.objects.create_user("moe", "m@test.com", "pw-12345-long", is_staff=True)
        areas.set_user_areas(staff, ["seo", "crm"])
        self.client.force_login(staff)
        self.client.post(f"/crm/sites/{self.site.id}/setup/", {"do": "buy", "number": "+15705550177", "source": "social"})
        self.assertFalse(TrackingNumber.objects.filter(number="+15705550177").exists(), "only owners spend money")

    def test_phone_formats(self):
        self.assertEqual(twilio.e164("(570) 555-0100"), "+15705550100")
        self.assertEqual(twilio.e164("1-570-555-0100"), "+15705550100")
        self.assertEqual(twilio.e164("555-0100"), "")
        self.assertEqual(twilio.pretty("+15705550100"), "(570) 555-0100")
