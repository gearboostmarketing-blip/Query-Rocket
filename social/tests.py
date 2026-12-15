from datetime import timedelta
from unittest import mock
from urllib.parse import parse_qs

import httpx
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from content.models import Item
from core import google
from core.crypto import encrypt
from core.models import Agency, AppSettings, Client, GoogleAccount, Site

from . import platforms, publish
from .models import Account, Publication

STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


class Fake:
    def __init__(self):
        self.calls = []

    def __call__(self, request):
        u = str(request.url)
        body = request.content.decode() if request.content else ""
        self.calls.append((request.method, u, body, dict(request.headers)))
        if "oauth/access_token" in u:
            return httpx.Response(200, json={"access_token": "long" if "fb_exchange_token" in u else "short"})
        if "/me/accounts" in u:
            return httpx.Response(200, json={"data": [{"id": "111", "name": "Joe's Auto", "access_token": "pagetok",
                                                        "instagram_business_account": {"id": "999", "username": "joesauto"}}]})
        if u.endswith("/111/feed"):
            return httpx.Response(200, json={"id": "111_222"})
        if u.endswith("/999/media"):
            return httpx.Response(200, json={"id": "c1"})
        if u.endswith("/999/media_publish"):
            return httpx.Response(200, json={"id": "ig1"})
        if "/ig1" in u:
            return httpx.Response(200, json={"permalink": "https://instagram.com/p/x"})
        if "linkedin.com/oauth/v2/accessToken" in u:
            return httpx.Response(200, json={"access_token": "litok", "expires_in": 5184000})
        if "userinfo" in u:
            return httpx.Response(200, json={"sub": "abc", "name": "Jared"})
        if "organizationAcls" in u:
            return httpx.Response(200, json={"elements": [{"organization": "urn:li:organization:42"}]})
        if "/rest/organizations/42" in u:
            return httpx.Response(200, json={"localizedName": "GearBoost Marketing"})
        if u.endswith("/rest/posts"):
            return httpx.Response(201, headers={"x-restli-id": "urn:li:share:7"})
        if u.endswith("/localPosts"):
            return httpx.Response(200, json={"name": "accounts/1/locations/9/localPosts/5", "searchUrl": "https://g.page/p/5"})
        return httpx.Response(404, json={"error": {"message": "not found"}})


@override_settings(STORAGES=STATIC, META_APP_ID="m", META_APP_SECRET="ms", LINKEDIN_CLIENT_ID="l", LINKEDIN_CLIENT_SECRET="ls")
class PostRocketTests(TestCase):
    def setUp(self):
        self.fake = Fake()
        platforms.TRANSPORT = google.TRANSPORT = httpx.MockTransport(self.fake)
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.joe = Client.objects.create(name="Joe's Auto", agency=gb, areas=["seo", "local", "content", "social"])
        self.site = Site.objects.create(name="Joe's", url="https://joesauto.com/", client=self.joe)
        self.joe.main_site = self.site
        self.joe.save()
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")
        app = AppSettings.load()
        app.areas_live = ["seo", "local", "content", "social"]
        app.save()
        self.client.force_login(self.owner)

    def tearDown(self):
        platforms.TRANSPORT = google.TRANSPORT = None

    def item(self, kind="social", status="approved", body="## Winter tip\nCheck your **tires** before the snow."):
        return Item.objects.create(client=self.joe, kind=kind, due=timezone.localdate(), title="Winter tip", body=body, status=status)

    def test_connect_meta_and_pick_pages(self):
        r = self.client.get(f"/social/sites/{self.site.id}/connect/meta/")
        self.assertIn("facebook.com/v26.0/dialog/oauth", r["Location"])
        state = parse_qs(r["Location"].split("?", 1)[1])["state"][0]
        self.client.get("/social/callback/meta/", {"state": state, "code": "abc"})
        r = self.client.get(f"/social/sites/{self.site.id}/accounts/")
        self.assertContains(r, "@joesauto")
        self.client.post(f"/social/sites/{self.site.id}/accounts/", {"do": "pick", "choice": ["fb111", "ig999"]})
        self.assertEqual(sorted(Account.objects.values_list("platform", flat=True)), ["facebook", "instagram"])
        fb = Account.objects.get(platform="facebook")
        self.assertNotIn("pagetok", fb.token_enc)
        self.assertEqual(self.client.get("/social/callback/meta/", {"state": "forged", "code": "x"}).status_code, 302)

    def test_connect_linkedin_lists_person_and_company(self):
        r = self.client.get(f"/social/sites/{self.site.id}/connect/linkedin/")
        state = parse_qs(r["Location"].split("?", 1)[1])["state"][0]
        self.client.get("/social/callback/linkedin/", {"state": state, "code": "abc"})
        r = self.client.get(f"/social/sites/{self.site.id}/accounts/")
        self.assertContains(r, "GearBoost Marketing")
        self.assertContains(r, "Jared (personal)")

    def test_only_approved_posts_publish_once_to_each_account(self):
        fb = Account.objects.create(client=self.joe, platform="facebook", external_id="111", name="Joe's", token_enc=encrypt("pagetok"))
        li = Account.objects.create(client=self.joe, platform="linkedin", external_id="urn:li:organization:42", name="GB", token_enc=encrypt("litok"))
        draft = self.item(status="draft")
        r = self.client.post(f"/social/items/{draft.id}/queue/", {"accounts": [fb.id]}, follow=True)
        self.assertContains(r, "Approve it first")
        it = self.item()
        self.client.post(f"/social/items/{it.id}/queue/", {"accounts": [fb.id, li.id], "when": ""})
        self.client.post(f"/social/items/{it.id}/queue/", {"accounts": [fb.id]})
        self.assertEqual(Publication.objects.count(), 2)
        Publication.objects.update(scheduled_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(publish.due(), 2)
        fb_call = next(c for c in self.fake.calls if c[1].endswith("/111/feed"))
        self.assertIn("message=Winter+tip%0ACheck+your+tires", fb_call[2], "markdown stripped for social")
        li_call = next(c for c in self.fake.calls if c[1].endswith("/rest/posts"))
        self.assertEqual(li_call[3]["linkedin-version"], "202609")
        it.refresh_from_db()
        self.assertEqual(it.status, "done")
        self.assertEqual(publish.due(), 0, "never posted twice")

    def test_instagram_needs_an_image_and_failures_show(self):
        ig = Account.objects.create(client=self.joe, platform="instagram", external_id="999", name="@joesauto", token_enc=encrypt("t"))
        it = self.item()
        p = Publication.objects.create(item=it, account=ig, scheduled_at=timezone.now())
        publish.due()
        p.refresh_from_db()
        self.assertEqual(p.status, "failed")
        self.assertIn("need an image", p.error)
        p2 = Publication.objects.create(item=self.item(), account=ig, scheduled_at=timezone.now(), image_url="https://joesauto.com/a.jpg")
        publish.due()
        p2.refresh_from_db()
        self.assertEqual((p2.status, p2.url), ("published", "https://instagram.com/p/x"))

    def test_google_profile_posts(self):
        from localrocket.models import GbpLink
        acct = GoogleAccount.objects.create(email="a@gb.test", refresh_token_enc=encrypt("r"), access_token_enc=encrypt("a"),
                                            access_expires_at=timezone.now() + timedelta(hours=1), can_manage_gbp=True)
        GbpLink.objects.create(client=self.joe, account=acct, account_name="accounts/1", location_name="locations/9", title="Joe's")
        gbp = publish.gbp_account(self.joe)
        it = self.item(kind="gbp")
        Publication.objects.create(item=it, account=gbp, scheduled_at=timezone.now(), link_url="https://joesauto.com/winter/")
        self.assertEqual(publish.due(), 1)
        call = next(c for c in self.fake.calls if c[1].endswith("/localPosts"))
        self.assertIn('"actionType":"LEARN_MORE"', call[2].replace(" ", ""))

    def test_hub_counts_published_posts(self):
        from data import metrics
        from data.models import Metric
        fb = Account.objects.create(client=self.joe, platform="facebook", external_id="111", name="Joe's", token_enc=encrypt("pagetok"))
        Publication.objects.create(item=self.item(), account=fb, scheduled_at=timezone.now(), status="published",
                                   published_at=timezone.now() - timedelta(days=1))
        metrics.rollup(self.joe, timezone.localdate() - timedelta(days=1))
        self.assertEqual(Metric.objects.get(source="social", metric="posts", dim="facebook").value, 1)

    def test_a_send_that_died_midway_is_never_resent_by_itself(self):
        fb = Account.objects.create(client=self.joe, platform="facebook", external_id="111", name="Joe's", token_enc=encrypt("t"))
        p = Publication.objects.create(item=self.item(), account=fb, scheduled_at=timezone.now() - timedelta(hours=1), status="sending")
        self.assertEqual(publish.due(), 0)
        p.refresh_from_db()
        self.assertEqual(p.status, "failed")
        self.assertFalse(any(c[1].endswith("/feed") for c in self.fake.calls))
