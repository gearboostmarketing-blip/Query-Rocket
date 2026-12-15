from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from core.crypto import encrypt
from core.models import Agency, AppSettings, Client, ClientAccess, Site, SiteConnector
from crm import leads
from crm.models import Lead, PhoneSettings, TrackingNumber
from data.ingest import find_or_create_person

from . import asking, widget
from .models import GbpLink, Review, ReviewRequest, ReviewSettings

STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


@override_settings(STORAGES=STATIC, TWILIO_ACCOUNT_SID="AC" + "1" * 32, TWILIO_AUTH_TOKEN="t")
class ReviewRequestTests(TestCase):
    def setUp(self):
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.joe = Client.objects.create(name="Joe's Auto", agency=gb, areas=["seo", "local", "crm"])
        self.site = Site.objects.create(name="Joe's", url="https://joesauto.com/", client=self.joe)
        self.joe.main_site = self.site
        self.joe.save()
        app = AppSettings.load()
        app.areas_live = ["seo", "local", "crm"]
        app.save()
        GbpLink.objects.create(client=self.joe, location_name="locations/1", review_link="https://g.page/r/joes/review", rating=4.8, review_count=40)
        PhoneSettings.objects.create(client=self.joe, texting_registered=True)
        TrackingNumber.objects.create(client=self.joe, number="+15705550199", source="organic")
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")
        self.client.force_login(self.owner)
        p = find_or_create_person(self.joe, phone="+15705551234", name="Mary Smith")
        self.lead, _ = leads.ensure_lead(p, "call")
        leads.set_stage(self.lead, Lead.WON)

    def test_nothing_is_sent_automatically(self):
        self.assertFalse(ReviewRequest.objects.exists())
        self.assertEqual([l.id for l in asking.to_ask(self.joe)], [self.lead.id])

    def test_the_marketer_asks_once_from_the_queue(self):
        with mock.patch("crm.twilio.send_text") as txt:
            self.client.post(f"/local/leads/{self.lead.id}/ask-review/", {"channel": "text", "next": f"/local/sites/{self.site.id}/requests/"})
            self.client.post(f"/local/leads/{self.lead.id}/ask-review/", {"channel": "text"})
        txt.assert_called_once()
        self.assertIn("Hi Mary, thank you for choosing Joe's Auto", txt.call_args[0][2])
        self.assertIn("https://g.page/r/joes/review", txt.call_args[0][2])
        self.assertEqual(asking.to_ask(self.joe), [])
        Review.objects.create(client=self.joe, review_id="r1", author="Mary S.", rating=5, text="Great", created_at=timezone.now())
        page = self.client.get(f"/local/sites/{self.site.id}/requests/")
        self.assertContains(page, "Reviewed 5★")

    def test_the_business_can_ask_from_their_own_login(self):
        u = User.objects.create_user("joe", "joe@joesauto.com", "pw-12345-long")
        ClientAccess.objects.create(user=u, client=self.joe)
        self.client.force_login(u)
        page = self.client.get(f"/my/leads/{self.lead.id}/")
        self.assertContains(page, "Ask for a Google review")
        with mock.patch("crm.twilio.send_text") as txt:
            self.client.post(f"/my/leads/{self.lead.id}/", {"do": "ask_review", "channel": "text"})
        txt.assert_called_once()
        self.assertEqual(ReviewRequest.objects.get().sent_by, u)

    def test_message_must_keep_the_link(self):
        self.client.post(f"/local/sites/{self.site.id}/requests/", {"do": "message", "message": "Please review us"})
        self.assertEqual(ReviewSettings.objects.get(client=self.joe).message, ReviewSettings.DEFAULT)

    def test_widget_sends_good_reviews_to_the_plugin(self):
        Review.objects.create(client=self.joe, review_id="a", author="Ann", rating=5, text="Fast and fair", created_at=timezone.now())
        Review.objects.create(client=self.joe, review_id="b", author="Bob", rating=2, text="Slow", created_at=timezone.now())
        self.assertIn("plugin", widget.push(self.joe))
        SiteConnector.objects.create(site=self.site, secret_enc=encrypt("s"), plugin_version="1.6.0", last_ok_at=timezone.now())
        with mock.patch("core.connector.call", return_value={"ok": True}) as call:
            self.client.post(f"/local/sites/{self.site.id}/requests/", {"do": "widget", "widget_on": "1", "min_stars": "4", "count": "6"})
        sent = call.call_args[0][3]
        self.assertEqual(([r["author"] for r in sent["reviews"]], sent["on"], sent["write_url"]), (["Ann"], True, "https://g.page/r/joes/review"))
