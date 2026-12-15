from datetime import timedelta
from unittest import mock

import httpx
from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from core import areas, google
from core.crypto import encrypt
from core.models import Agency, Client, GoogleAccount, Site
from data.models import Person

from . import sync
from .models import GbpDaily, GbpLink, Review, ReviewRequest

STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


def google_api(request):
    u = str(request.url)
    if "mybusinessaccountmanagement" in u:
        return httpx.Response(200, json={"accounts": [{"name": "accounts/1"}]})
    if "mybusinessbusinessinformation" in u:
        return httpx.Response(200, json={"locations": [{"name": "locations/9", "title": "Joe's Auto",
                                                         "storefrontAddress": {"addressLines": ["1 Main St"], "locality": "Middleburg"},
                                                         "metadata": {"newReviewUri": "https://g.page/r/joes/review"}}]})
    if "fetchMultiDailyMetricsTimeSeries" in u:
        day = timezone.localdate() - timedelta(days=1)
        dv = lambda v: {"datedValues": [{"date": {"year": day.year, "month": day.month, "day": day.day}, "value": str(v)}]}
        return httpx.Response(200, json={"multiDailyMetricTimeSeries": [{"dailyMetricTimeSeries": [
            {"dailyMetric": "BUSINESS_IMPRESSIONS_MOBILE_MAPS", "timeSeries": dv(120)},
            {"dailyMetric": "BUSINESS_IMPRESSIONS_DESKTOP_SEARCH", "timeSeries": dv(30)},
            {"dailyMetric": "CALL_CLICKS", "timeSeries": dv(4)},
            {"dailyMetric": "BUSINESS_DIRECTION_REQUESTS", "timeSeries": dv(7)}]}]})
    if u.endswith("/reply"):
        return httpx.Response(200, json={"comment": "Thanks!"})
    if "/reviews" in u:
        return httpx.Response(200, json={"averageRating": 4.6, "totalReviewCount": 88, "reviews": [
            {"reviewId": "r1", "reviewer": {"displayName": "Mary"}, "starRating": "FIVE", "comment": "Great brake job",
             "createTime": timezone.now().isoformat()},
            {"reviewId": "r2", "reviewer": {"displayName": "Bob"}, "starRating": "TWO", "comment": "Slow",
             "createTime": timezone.now().isoformat(), "reviewReply": {"comment": "Sorry Bob", "updateTime": timezone.now().isoformat()}}]})
    return httpx.Response(404, json={})


@override_settings(STORAGES=STATIC)
class LocalRocketTests(TestCase):
    def setUp(self):
        google.TRANSPORT = httpx.MockTransport(google_api)
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.joe = Client.objects.create(name="Joe's Auto", agency=gb, areas=["seo", "local", "crm", "data"])
        self.site = Site.objects.create(name="Joe's", url="https://joesauto.com/", client=self.joe, place_id="ChIJabc")
        self.joe.main_site = self.site
        self.joe.save()
        self.acct = GoogleAccount.objects.create(email="agency@gb.test", refresh_token_enc=encrypt("r"), access_token_enc=encrypt("a"),
                                                 access_expires_at=timezone.now() + timedelta(hours=1), can_manage_gbp=True)
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")
        self.client.force_login(self.owner)

    def tearDown(self):
        google.TRANSPORT = None

    def link(self):
        return GbpLink.objects.create(client=self.joe, account=self.acct, account_name="accounts/1", location_name="locations/9",
                                      title="Joe's Auto", review_link="https://g.page/r/joes/review")

    def test_pick_a_profile_and_pull_numbers_and_reviews(self):
        r = self.client.get(f"/local/sites/{self.site.id}/profile/?find=1")
        self.assertContains(r, "Joe&#x27;s Auto · 1 Main St, Middleburg")
        self.client.post(f"/local/sites/{self.site.id}/profile/", {"do": "pick", "account": self.acct.id,
                                                                    "location": "accounts/1|locations/9|Joe's Auto|https://g.page/r/joes/review"})
        link = GbpLink.objects.get()
        self.assertEqual((link.rating, link.review_count, link.error), (4.6, 88, ""))
        day = GbpDaily.objects.get()
        self.assertEqual((day.views, day.calls, day.directions), (150, 4, 7))
        self.assertEqual(Review.objects.count(), 2)
        self.assertEqual(Review.objects.get(review_id="r2").reply, "Sorry Bob")
        sync.sync(link)
        self.assertEqual(Review.objects.count(), 2, "syncing again never duplicates")

    def test_numbers_reach_the_data_hub(self):
        from data import metrics
        from data.models import Metric
        sync.sync(self.link())
        metrics.rollup(self.joe, timezone.localdate() - timedelta(days=1))
        self.assertEqual(Metric.objects.get(source="local", metric="views").value, 150)
        self.assertEqual(Metric.objects.get(source="local", metric="calls").value, 4)

    def test_ai_draft_then_a_person_posts(self):
        self.link()
        r1 = Review.objects.create(client=self.joe, review_id="r9", author="Mary", rating=5, text="Great", created_at=timezone.now())
        with override_settings(ANTHROPIC_API_KEY="k"), mock.patch("core.ai._call_tool", return_value={"reply": "Thank you, Mary!"}):
            self.client.post(f"/local/sites/{self.site.id}/reviews/", {"do": "draft", "review": r1.id})
        r1.refresh_from_db()
        self.assertEqual((r1.draft, r1.reply), ("Thank you, Mary!", ""), "a draft is never posted by itself")
        self.client.post(f"/local/sites/{self.site.id}/reviews/", {"do": "post", "review": r1.id, "text": "Thank you, Mary! See you soon."})
        r1.refresh_from_db()
        self.assertEqual(r1.reply, "Thank you, Mary! See you soon.")
        self.assertEqual(r1.replied_by, self.owner)

    def test_ask_a_won_customer_for_a_review_once(self):
        from crm.models import Lead
        from data.ingest import find_or_create_person
        self.link()
        p = find_or_create_person(self.joe, email="mary@example.com", name="Mary Smith")
        lead = Lead.objects.create(client=self.joe, person=p, stage="won", created_at=timezone.now())
        with override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
            self.client.post(f"/local/leads/{lead.id}/ask-review/", {"channel": "email"})
            r = self.client.post(f"/local/leads/{lead.id}/ask-review/", {"channel": "email"}, follow=True)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("https://g.page/r/joes/review", mail.outbox[0].body)
        self.assertIn("Hi Mary,", mail.outbox[0].body)
        self.assertContains(r, "already asked")
        self.assertEqual(ReviewRequest.objects.count(), 1)
        self.assertIn("Ask for a Google review", self.client.get(f"/crm/leads/{lead.id}/").content.decode().replace("Ask for a Google review.", "Ask for a Google review"))

    def test_google_sign_in_asks_for_business_listings_only_when_needed(self):
        self.assertNotIn("business.manage", google.auth_url("s"))
        self.assertIn("business.manage", google.auth_url("s", gbp=True))

    def test_local_area_access(self):
        tristan = User.objects.create_user("tristan", "t@test.com", "pw-12345-long", is_staff=True)
        areas.set_user_areas(tristan, ["seo"])
        self.client.force_login(tristan)
        self.assertEqual(self.client.get(f"/local/sites/{self.site.id}/reviews/").status_code, 403)
