"""Each test here is a bug that really happened. Keep them passing."""
from datetime import date, timedelta
from unittest import mock

import httpx
from django.contrib.auth.models import User
from django.test import override_settings
from django.utils import timezone

from core import connector, crawler, google
from core.crypto import encrypt
from core.models import Autopilot, CrawlRun, Fix, PageDaily, SiteConnector
from core.tests import BASE, SECRET, Base, FakeWordPress, site_handler


class CrawlStability(Base):
    def test_one_malformed_link_never_stops_a_crawl(self):
        def handler(req):
            r = site_handler(req)
            if req.url.path == "/":
                return httpx.Response(200, headers={"content-type": "text/html"}, text=r.text + '<a href="http://[site_url]/x">x</a>')
            return r
        crawler.TRANSPORT = httpx.MockTransport(handler)
        self.crawl()
        self.assertEqual(CrawlRun.objects.latest("id").status, "done")

    def test_a_page_that_fails_once_keeps_its_details_and_nothing_is_deleted(self):
        self.crawl()
        before = set(self.site.pages.values_list("url", flat=True))
        title = self.site.pages.get(url=f"{BASE}/brakes/").title

        def handler(req):
            if req.url.path == "/brakes/":
                raise httpx.ConnectError("blip", request=req)
            return site_handler(req)
        crawler.TRANSPORT = httpx.MockTransport(handler)
        self.crawl()
        self.assertEqual(before - set(self.site.pages.values_list("url", flat=True)), set())
        page = self.site.pages.get(url=f"{BASE}/brakes/")
        self.assertEqual((page.title, page.status_code), (title, None))

    def test_a_dead_crawl_doesnt_block_the_next_one(self):
        from core.tasks import start_crawl
        old = CrawlRun.objects.create(site=self.site, status="running", started_at=timezone.now() - timedelta(hours=2))
        self.assertIsNone(self.site.active_crawl)
        self.assertNotEqual(start_crawl(self.site).id, old.id)
        old.refresh_from_db()
        self.assertEqual(old.status, "failed")
        alive = CrawlRun.objects.create(site=self.site, status="running", started_at=timezone.now() - timedelta(hours=2),
                                        heartbeat_at=timezone.now())
        self.assertFalse(alive.is_stuck)


class ConnectionStability(Base):
    def setUp(self):
        super().setUp()
        SiteConnector.objects.create(site=self.site, secret_enc=encrypt(SECRET))
        self.site.refresh_from_db()

    def use(self, handler):
        connector.TRANSPORT = httpx.MockTransport(handler)

    def test_follows_www_and_remembers_it(self):
        wp = FakeWordPress()

        def handler(req):
            if not req.url.host.startswith("www."):
                return httpx.Response(301, headers={"location": str(req.url).replace("://", "://www.")})
            return wp.handler(req)
        self.use(handler)
        self.assertTrue(connector.test_connection(self.site))
        self.site.refresh_from_db()
        self.assertEqual(self.site.url, BASE.replace("://", "://www.") + "/")

    def test_never_follows_to_another_website(self):
        self.use(lambda r: httpx.Response(301, headers={"location": "https://evil.test/"}))
        self.assertFalse(connector.test_connection(self.site))

    def test_a_web_page_is_not_a_connection(self):
        self.use(lambda r: httpx.Response(200, text="<title>Just a moment...</title>"))
        self.assertFalse(connector.test_connection(self.site))
        self.assertIn("instead of the plugin", self.site.connector.last_error)

    def test_wrong_key_says_so(self):
        self.use(lambda r: httpx.Response(401, json={"code": "qr_unauthorized", "message": "Bad signature."}))
        connector.test_connection(self.site)
        self.assertIn("key doesn't match", self.site.connector.last_error)

    def test_a_slow_site_never_gets_the_same_change_twice(self):
        n = []

        def slow(req):
            n.append(1)
            raise httpx.ReadTimeout("slow", request=req)
        self.use(slow)
        with self.assertRaises(connector.ConnectorError):
            connector.call(self.site, "POST", "/draft", {"title": "t"})
        self.assertEqual(len(n), 1)

    def test_one_bad_moment_heals_itself(self):
        from core.tasks_apply import heal_connections
        self.use(lambda r: httpx.Response(502, text="bad gateway"))
        connector.test_connection(self.site)
        self.assertFalse(self.site.connector.is_connected)
        self.use(FakeWordPress().handler)
        heal_connections()
        self.assertTrue(SiteConnector.objects.get(site=self.site).is_connected)


class FixStatusStability(Base):
    def setUp(self):
        super().setUp()
        self.crawl()
        self.wp = FakeWordPress()
        connector.TRANSPORT = httpx.MockTransport(self.wp.handler)
        SiteConnector.objects.create(site=self.site, secret_enc=encrypt(SECRET))
        self.site.refresh_from_db()
        connector.test_connection(self.site)
        connector.sync_wp_pages(self.site)
        self.page = self.site.pages.get(url=f"{BASE}/brakes/")

    def fix(self, value, **kw):
        return Fix.objects.create(site=self.site, page=self.page, kind=kw.pop("kind", "title"), new_value=value, status="approved", decided_by="you", **kw)

    def test_curly_quotes_and_dashes_are_the_same_text(self):
        self.assertEqual(connector.same_text("Joe&#8217;s Shop &#8211; Kinston"), connector.same_text("Joe's Shop - Kinston"))
        self.assertNotEqual(connector.same_text("Joe's Shop"), connector.same_text("Joe's Garage"))

    def test_two_fixes_in_a_row_to_one_title(self):
        for title in ("First title for the brakes page", "Second title for the brakes page"):
            f = self.fix(title)
            f.page.refresh_from_db()
            connector.apply(f)
            self.assertEqual(f.status, "applied")

    def test_issues_clear_when_a_fix_goes_live(self):
        """The red issue used to stay until the next weekly crawl."""
        from core.checks import run_checks
        self.page.meta_description = ""
        self.page.save()
        run_checks(self.site)
        self.assertTrue(self.site.issues.filter(page=self.page, code="meta_missing").exists())
        desc = "Brake repair in Kinston done right, with free inspections and same-day service on most cars and trucks."
        f = self.fix(desc, kind="meta_description")
        connector.apply(f)

        crawler.TRANSPORT = connector.TRANSPORT
        from core.tasks_apply import verify_fix
        verify_fix.apply(args=[f.id, 0])
        f.refresh_from_db()
        self.assertEqual(f.status, "verified")
        self.page.refresh_from_db()
        self.assertEqual(self.page.meta_description, desc)
        self.assertFalse(self.site.issues.filter(page=self.page, code="meta_missing").exists())

    def test_a_slow_cache_isnt_a_failure(self):
        from core.tasks_apply import recheck_unverified
        f = self.fix("Cached title for the brakes page")
        connector.apply(f)
        Fix.objects.filter(id=f.id).update(applied_at=timezone.now() - timedelta(hours=5), error="not visible")
        recheck_unverified()
        f.refresh_from_db()
        self.assertEqual((f.status, f.error), ("verified", ""))

    def test_failed_fix_can_be_tried_again_and_isnt_rewritten(self):
        from core.fixer import _has_open_or_recent
        f = self.fix("A new title for the brakes page")
        Fix.objects.filter(id=f.id).update(status="failed", error="x")
        self.assertTrue(_has_open_or_recent(self.page, "title"))
        self.client.force_login(User.objects.create_superuser("j", "j@x.com", "pw-12345-long"))
        self.wp.fields["title"]["/brakes/"] = "Someone else's title"
        self.client.post(f"/fix/{f.id}/", {"action": "retry"})
        f.refresh_from_db()
        self.assertIn(f.status, ("applied", "verified"))

    def test_missing_google_data_never_reverts_a_fix(self):
        from core.outcomes import evaluate
        Autopilot.objects.create(site=self.site, enabled=True, kinds=["title"], auto_revert=True)
        f = Fix.objects.create(site=self.site, page=self.page, kind="title", new_value="x", status="verified", decided_by="autopilot",
                               change_id="1", applied_at=timezone.now() - timedelta(days=32),
                               baseline={"page": {"clicks": 40, "impressions": 900}, "site": {"clicks": 400, "impressions": 9000}})
        for d in range(3):  # the sync died three days in
            PageDaily.objects.create(site=self.site, url=self.page.url, date=date.today() - timedelta(days=31 - d), clicks=1, impressions=20, position=5)
        with mock.patch("core.connector.call") as call:
            self.assertEqual(evaluate(f), "")
            call.assert_not_called()
        f.refresh_from_db()
        self.assertEqual((f.status, f.outcome_status), ("verified", ""))


class SpeedScreen(Base):
    def setUp(self):
        super().setUp()
        self.crawl()
        self.client.force_login(User.objects.create_superuser("j", "j@x.com", "pw-12345-long"))

    def test_results_and_failures_both_show(self):
        ok = {"lighthouseResult": {"categories": {"performance": {"score": 0.41}}, "audits": {}}}
        google.TRANSPORT = httpx.MockTransport(lambda r: httpx.Response(500, json={"error": {"message": "Lighthouse returned error"}})
                                               if "brakes" in str(r.url) else httpx.Response(200, json=ok))
        self.assertContains(self.client.get(f"/sites/{self.site.id}/speed/"), "No speed tests yet")
        with override_settings(SPEED_PAGES_PER_SITE=20):
            self.client.post(f"/sites/{self.site.id}/google-check/speed/")
        r = self.client.get(f"/sites/{self.site.id}/speed/")
        self.assertContains(r, "Lighthouse returned error")
        self.assertContains(r, ">41<")
        self.assertNotContains(r, "Testing page")

    def test_one_page_can_be_tested(self):
        page = self.site.pages.get(url=f"{BASE}/brakes/")
        google.TRANSPORT = httpx.MockTransport(lambda r: httpx.Response(200, json={"lighthouseResult": {"categories": {"performance": {"score": 0.93}}}}))
        self.client.post(f"/sites/{self.site.id}/google-check/speed/", {"page": page.id})
        self.assertEqual(list(self.site.pages.exclude(psi_score=None).values_list("id", "psi_score")), [(page.id, 93)])




class PluginUpdates(Base):
    """Client sites update the connector from their own Plugins screen; this app is where the new version comes from."""

    def test_the_zip_is_the_plugin_in_this_repo(self):
        import zipfile
        from django.conf import settings
        from core.plugin_release import NOTES, ZIP, release
        folder = settings.BASE_DIR / "wordpress-plugin"
        files = {str(p.relative_to(folder)): p.read_bytes() for p in (folder / "query-rocket-connector").rglob("*") if p.is_file()}
        with zipfile.ZipFile(ZIP) as z:
            zipped = {n: z.read(n) for n in z.namelist() if not n.endswith("/")}
        self.assertEqual(zipped, files, "Rebuild query-rocket-connector.zip")
        self.assertIn(release()["version"], NOTES)
        self.assertIn(f"define('QR_VERSION', '{release()['version']}');".encode(), files["query-rocket-connector/query-rocket-connector.php"])

    @override_settings(DOMAIN="hub.test")
    def test_a_site_can_read_the_newest_version_and_download_exactly_that_file(self):
        import hashlib
        self.client.logout()
        info = self.client.get("/connector/update.json").json()
        self.assertTrue(info["package"].startswith("https://hub.test/connector/"))
        r = self.client.get(info["package"].replace("https://hub.test", ""))
        self.assertEqual((r.status_code, hashlib.sha256(r.content).hexdigest()), (200, info["sha256"]))
        self.assertEqual(self.client.get("/connector/query-rocket-connector-0.0.1.zip").status_code, 404)

    @override_settings(DOMAIN="hub.test")
    def test_the_update_address_is_sent_once_and_never_breaks_a_connection(self):
        SiteConnector.objects.filter(site=self.site).delete()
        conn = SiteConnector.objects.create(site=self.site, secret_enc=encrypt(SECRET))
        sent, answer = [], {"plugin_version": "1.8.0", "update_hub": ""}

        def handler(req):
            if req.url.path.endswith("/updates"):
                sent.append(req.content)
                return httpx.Response(500, json={"message": "broken"})
            return httpx.Response(200, json=answer)
        connector.TRANSPORT = httpx.MockTransport(handler)
        self.assertTrue(connector.test_connection(self.site))
        self.assertIn(b"https://hub.test", sent[0])
        n = len(sent)
        for hub in ("https://hub.test", None):  # already set, and an older plugin that doesn't know the setting
            answer["update_hub"] = hub
            if hub is None:
                del answer["update_hub"]
            self.assertTrue(connector.test_connection(self.site))
        self.assertEqual(len(sent), n)
        conn.refresh_from_db()
        self.assertEqual(conn.last_error, "")
