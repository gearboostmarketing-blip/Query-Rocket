import hashlib
import hmac
import json
import time
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from core import areas
from core.crypto import encrypt
from core.models import Agency, AppSettings, Client, Site, SiteConnector

from . import ingest, sources, tasks
from .models import Collector, Event, Person, Visitor

SECRET = "plugin-secret-123"
UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148"
STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


class SourceTests(TestCase):
    def test_where_visits_come_from(self):
        own = ["godscountrymaples.com"]
        c = lambda url, ref="": sources.classify(url, ref, own)[:2]
        self.assertEqual(c("https://godscountrymaples.com/", "https://www.google.com/"), ("google", "organic"))
        self.assertEqual(c("https://godscountrymaples.com/", "https://chatgpt.com/"), ("chatgpt", "ai"))
        self.assertEqual(c("https://godscountrymaples.com/?utm_source=chatgpt.com"), ("chatgpt", "ai"))
        self.assertEqual(c("https://godscountrymaples.com/", "https://www.perplexity.ai/search?q=x"), ("perplexity", "ai"))
        self.assertEqual(c("https://godscountrymaples.com/?gclid=abc"), ("google", "cpc"))
        self.assertEqual(c("https://godscountrymaples.com/", "https://l.facebook.com/"), ("facebook", "social"))
        self.assertEqual(c("https://godscountrymaples.com/", ""), ("direct", "direct"))
        self.assertEqual(c("https://godscountrymaples.com/b/", "https://godscountrymaples.com/a/"), ("direct", "direct"))
        self.assertEqual(c("https://godscountrymaples.com/", "https://www.bing.com/"), ("bing", "organic"))
        self.assertEqual(c("https://godscountrymaples.com/", "https://pafarmfresh.org/list"), ("pafarmfresh.org", "referral"))
        self.assertEqual(c("https://x.com/?utm_source=newsletter&utm_medium=email&utm_campaign=dec"), ("newsletter", "email"))

    def test_bots_and_devices(self):
        self.assertTrue(sources.is_bot("Googlebot/2.1"))
        self.assertTrue(sources.is_bot(""))
        self.assertFalse(sources.is_bot(UA))
        self.assertEqual(sources.device(UA), "mobile")


@override_settings(STORAGES=STATIC)
class CollectTests(TestCase):
    def setUp(self):
        cache.clear()
        self.cc = Agency.objects.get_or_create(name="Cache Copy & SEO")[0]
        self.gcm = Client.objects.create(name="God's Country Maples", agency=self.cc, areas=["seo", "local", "data"])
        self.main = Site.objects.create(name="GCM", url="https://godscountrymaples.com/", client=self.gcm)
        self.shop = Site.objects.create(name="GCM shop", url="https://shop.godscountrymaples.com/", client=self.gcm)
        self.gcm.main_site = self.main
        self.gcm.save()
        for s in (self.main, self.shop):
            SiteConnector.objects.create(site=s, secret_enc=encrypt(SECRET), plugin_version="1.4.0", last_ok_at=timezone.now())
            Collector.objects.create(site=s, enabled=True)
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")

    def post(self, site, events, ua=UA, server=False, secret=SECRET, ts=None):
        body = json.dumps({"events": events, "ua": ua, "server": server}).encode()
        ts = str(ts or int(time.time()))
        sig = hmac.new(secret.encode(), f"{ts}\n".encode() + hashlib.sha256(body).hexdigest().encode(), hashlib.sha256).hexdigest()
        return self.client.post("/data/collect/", body, content_type="application/json",
                                HTTP_X_QR_SITE=str(site.id), HTTP_X_QR_TIMESTAMP=ts, HTTP_X_QR_SIGNATURE=sig)

    def pv(self, vid, url="https://godscountrymaples.com/", ref="", s="s1"):
        return {"k": "pageview", "v": vid, "s": s, "t": int(time.time() * 1000), "u": url, "r": ref, "ti": "Home"}

    def test_signed_events_are_kept_and_unsigned_refused(self):
        r = self.post(self.main, [self.pv("visitor0001", ref="https://chatgpt.com/")])
        self.assertEqual(r.json(), {"kept": 1})
        e = Event.objects.get()
        self.assertEqual((e.source, e.medium, e.path, e.client_id), ("chatgpt", "ai", "/", self.gcm.id))
        v = Visitor.objects.get()
        self.assertEqual((v.first_source, v.device), ("chatgpt", "mobile"))
        self.assertEqual(self.post(self.main, [self.pv("visitor0001")], secret="wrong").status_code, 401)
        self.assertEqual(self.post(self.main, [self.pv("visitor0001")], ts=int(time.time()) - 900).status_code, 401)
        Collector.objects.filter(site=self.main).update(enabled=False)
        self.assertEqual(self.post(self.main, [self.pv("visitor0001")]).status_code, 403)
        self.assertEqual(Event.objects.count(), 1)

    def test_bots_junk_and_browser_orders_are_dropped(self):
        self.assertEqual(self.post(self.main, [self.pv("visitor0001")], ua="Googlebot/2.1").json(), {"kept": 0})
        junk = [{"k": "nope"}, "x", {"k": "pageview", "v": "bad id!", "u": "https://godscountrymaples.com/"},
                {"k": "order", "v": "visitor0001", "val": 9999}]
        self.assertEqual(self.post(self.main, junk).json(), {"kept": 1})  # the pageview, without the bad visitor id
        self.assertEqual(Event.objects.get().visitor, None)
        self.assertFalse(Event.objects.filter(kind="order").exists())
        too_big = json.dumps({"events": [], "pad": "x" * 70000}).encode()
        r = self.client.post("/data/collect/", too_big, content_type="application/json", HTTP_X_QR_SITE=str(self.main.id))
        self.assertEqual(r.status_code, 413)

    def test_form_identifies_a_person_and_joins_earlier_visits_across_sites(self):
        self.post(self.main, [self.pv("visitor0001", ref="https://www.google.com/")])
        self.post(self.shop, [self.pv("visitor0001", url="https://shop.godscountrymaples.com/syrup/", s="s2")])
        r = self.post(self.shop, [{"k": "form", "v": "visitor0001", "s": "s2", "u": "https://shop.godscountrymaples.com/contact/",
                                   "id": {"email": "Mary@Example.com ", "phone": "(570) 555-0100", "name": "Mary"}}])
        self.assertEqual(r.json(), {"kept": 1})
        p = Person.objects.get()
        self.assertEqual((p.email, p.phone, p.name, p.first_source), ("mary@example.com", "5705550100", "Mary", "google"))
        self.assertNotIn("mary", p.email_enc)
        self.assertEqual(p.events.count(), 3, "earlier page views joined to her")
        # Same person again by email in another case, from a new browser.
        self.post(self.main, [{"k": "form", "v": "visitor0002", "u": "https://godscountrymaples.com/", "id": {"email": "MARY@example.com"}}])
        self.assertEqual(Person.objects.count(), 1)
        self.assertEqual(Visitor.objects.filter(person=p).count(), 2)

    def test_anonymous_visitors_are_never_identified_and_gpc_means_dont_share(self):
        self.post(self.main, [{"k": "form", "v": "a_anonymous01", "u": "https://godscountrymaples.com/", "id": {"email": "x@example.com"}}])
        self.assertFalse(Person.objects.exists())
        self.assertTrue(Visitor.objects.get().anonymous)
        self.post(self.main, [dict(self.pv("visitor0003"), gpc=1),
                              {"k": "form", "v": "visitor0003", "u": "https://godscountrymaples.com/", "id": {"email": "g@example.com"}}])
        self.assertTrue(Person.objects.get(email_hash=ingest.email_hash("g@example.com")).do_not_sell)

    def test_server_orders_carry_value_and_identity(self):
        self.post(self.shop, [self.pv("visitor0004", url="https://shop.godscountrymaples.com/")])
        r = self.post(self.shop, [{"k": "order", "v": "visitor0004", "u": "https://shop.godscountrymaples.com/checkout/", "val": "54.90",
                                   "id": {"email": "buyer@example.com"}, "p": {"order": "1042"}}], server=True, ua="")
        self.assertEqual(r.json(), {"kept": 1})
        o = Event.objects.get(kind="order")
        self.assertEqual((o.value_cents, o.props["order"]), (5490, "1042"))
        self.assertEqual(o.person.how_known, "order")

    def test_rate_limit(self):
        with mock.patch("data.views.RATE_PER_MINUTE", 1):
            self.post(self.main, [self.pv("visitor0001")])
            self.post(self.main, [self.pv("visitor0001")])
            self.assertEqual(self.post(self.main, [self.pv("visitor0001")]).status_code, 429)

    def test_old_data_is_pruned(self):
        self.post(self.main, [self.pv("visitor0001")])
        Event.objects.update(ts=timezone.now() - timedelta(days=800))
        Visitor.objects.update(last_seen=timezone.now() - timedelta(days=500))
        tasks.prune()
        self.assertFalse(Event.objects.exists())
        self.assertFalse(Visitor.objects.exists())

    # ---------------------------------------------------------- pages

    def test_pages_people_journey_export_and_erase(self):
        self.post(self.main, [self.pv("visitor0001", ref="https://www.google.com/"),
                              {"k": "call_click", "v": "visitor0001", "s": "s1", "u": "https://godscountrymaples.com/"},
                              {"k": "form", "v": "visitor0001", "s": "s1", "u": "https://godscountrymaples.com/contact/",
                               "id": {"email": "mary@example.com", "name": "Mary"}}])
        self.client.force_login(self.owner)
        r = self.client.get(f"/data/sites/{self.shop.id}/website/")
        self.assertContains(r, "Where visits come from")
        self.assertContains(r, "Tapped to call")
        r = self.client.get(f"/data/sites/{self.main.id}/people/?q=mary@example.com")
        self.assertContains(r, "Mary")
        p = Person.objects.get()
        r = self.client.get(f"/data/people/{p.id}/")
        self.assertContains(r, "Sent a form")
        self.assertContains(r, "Search · google")
        export = json.loads(self.client.get(f"/data/people/{p.id}/?export=1").content)
        self.assertEqual(export["email"], "mary@example.com")
        self.assertEqual(len(export["events"]), 3)
        self.client.post(f"/data/people/{p.id}/", {"do": "forget"})
        self.assertFalse(Person.objects.exists())
        self.assertFalse(Event.objects.filter(visitor__vid="visitor0001").exists())

    def test_only_people_with_the_data_area_get_in(self):
        tristan = User.objects.create_user("tristan", "t@test.com", "pw-12345-long", is_staff=True)
        areas.set_user_areas(tristan, ["seo"])
        self.client.force_login(tristan)
        self.assertEqual(self.client.get(f"/data/sites/{self.main.id}/").status_code, 403)
        areas.set_user_areas(tristan, ["seo", "data"])
        self.assertEqual(self.client.get(f"/data/sites/{self.main.id}/").status_code, 200)

    def test_data_tab_shows_once_live_and_in_the_plan(self):
        self.client.force_login(self.owner)
        page = self.client.get(f"/sites/{self.main.id}/").content.decode()
        self.assertNotIn(f'href="/data/sites/{self.main.id}/"', page, "off until switched on for the server")
        app = AppSettings.load()
        app.areas_live = ["seo", "local", "data"]
        app.save()
        page = self.client.get(f"/sites/{self.shop.id}/").content.decode()
        self.assertIn(f'href="/data/sites/{self.main.id}/"', page, "Data lives on the main site")

    def test_setup_pushes_settings_to_the_plugin(self):
        Collector.objects.all().delete()
        self.client.force_login(self.owner)
        with mock.patch("core.connector.call") as call:
            r = self.client.post(f"/data/sites/{self.main.id}/setup/", {"site": self.shop.id, "do": "on", "consent_mode": "optin"}, follow=True)
        self.assertContains(r, "Collection is on for shop.godscountrymaples.com")
        col = Collector.objects.get(site=self.shop)
        self.assertEqual((col.enabled, col.consent_mode, col.hub_url), (True, "optin", "http://testserver"))
        args = call.call_args[0]
        self.assertEqual((args[1], args[2]), ("POST", "/collect-config"))
        self.assertEqual(args[3]["site_id"], self.shop.id)
        SiteConnector.objects.filter(site=self.main).update(plugin_version="1.3.0")
        r = self.client.post(f"/data/sites/{self.main.id}/setup/", {"site": self.main.id, "do": "on"}, follow=True)
        self.assertContains(r, "Update the Query Rocket Connector plugin to 1.4.0")


@override_settings(STORAGES=STATIC)
class MetricHubTests(TestCase):
    def setUp(self):
        from datetime import date
        self.day = timezone.localdate() - timedelta(days=1)
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.joe = Client.objects.create(name="Joe's Auto", agency=gb, areas=["seo", "data", "crm"])
        self.site = Site.objects.create(name="Joe's", url="https://joesauto.com/", client=self.joe)
        self.joe.main_site = self.site
        self.joe.save()
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")

    def _at(self, hour=12):
        from datetime import datetime, time as t
        return timezone.make_aware(datetime.combine(self.day, t(hour, 0)))

    def fill(self):
        from core.models import AIAnswer, AIScan, AnalyticsDaily, PageDaily
        from crm.models import Call, Lead, TrackingNumber
        PageDaily.objects.create(site=self.site, url="https://joesauto.com/", date=self.day, clicks=40, impressions=900)
        AnalyticsDaily.objects.create(site=self.site, path="/", date=self.day, sessions=55, key_events=3)
        v = Visitor.objects.create(client=self.joe, vid="visitor0001", first_seen=self._at(), last_seen=self._at(), first_medium="ai", first_source="chatgpt")
        Event.objects.create(client=self.joe, site=self.site, visitor=v, ts=self._at(), kind="pageview", session="s1", medium="ai", source="chatgpt")
        Event.objects.create(client=self.joe, site=self.site, visitor=v, ts=self._at(), kind="call_click", session="s1")
        p = Person.objects.create(client=self.joe, first_seen=self._at(), last_seen=self._at(), name="Mary")
        Lead.objects.create(client=self.joe, person=p, stage="won", value_cents=64000, medium="ai", created_at=self._at(9),
                            first_response_at=self._at(9).replace(minute=12), closed_at=self._at(15))
        tn = TrackingNumber.objects.create(client=self.joe, number="+15705550111", source="organic")
        Call.objects.create(client=self.joe, tracking=tn, call_sid="CA1", started_at=self._at(), status="missed", first_time=True)
        scan = AIScan.objects.create(site=self.site, status=AIScan.DONE, finished_at=self._at())
        AIAnswer.objects.create(scan=scan, prompt_text="q", engine="chatgpt", mentioned=True, cited=True, position=1)

    def test_rollup_pulls_every_source_into_one_place(self):
        from . import metrics
        from .models import Metric
        self.fill()
        metrics.rollup(self.joe, self.day)
        m = {(x.source, x.metric, x.dim): x.value for x in Metric.objects.filter(client=self.joe, date=self.day)}
        self.assertEqual(m[("seo", "clicks", "")], 40)
        self.assertEqual(m[("seo", "organic_sessions", "")], 55)
        self.assertEqual(m[("web", "visits", "ai")], 1)
        self.assertEqual(m[("web", "actions", "ai")], 1)
        self.assertEqual(m[("crm", "won_value_cents", "ai")], 64000)
        self.assertEqual(m[("crm", "response_minutes", "")], 12)
        self.assertEqual(m[("calls", "missed", "")], 1)
        self.assertEqual(m[("calls", "calls", "organic")], 1)
        self.assertEqual(m[("aieo", "score", "")], 100)
        n = Metric.objects.count()
        metrics.rollup(self.joe, self.day)
        self.assertEqual(Metric.objects.count(), n, "running again replaces, never duplicates")

    def test_one_broken_collector_doesnt_stop_the_rest(self):
        from . import metrics
        from .models import Metric
        def broken(client, day):
            raise RuntimeError("boom")
        metrics.COLLECTORS.append(broken)
        try:
            self.fill()
            metrics.rollup(self.joe, self.day)
        finally:
            metrics.COLLECTORS.remove(broken)
        self.assertTrue(Metric.objects.filter(source="seo", metric="clicks").exists())

    def test_dashboard_and_csv(self):
        from . import metrics
        self.fill()
        metrics.rollup(self.joe, self.day)
        self.client.force_login(self.owner)
        r = self.client.get(f"/data/sites/{self.site.id}/")
        self.assertContains(r, "Google search clicks")
        self.assertContains(r, "Won value")
        self.assertContains(r, "$640.00")
        self.assertContains(r, "AI answers")
        csv_text = self.client.get(f"/data/sites/{self.site.id}/export.csv").content.decode()
        self.assertIn("seo,clicks,,40.0", csv_text)
        r = self.client.post(f"/data/sites/{self.site.id}/", follow=True)
        self.assertContains(r, "Numbers refreshed")
