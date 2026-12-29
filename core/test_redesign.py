"""The 2027 layout: one app, Home, rankings, links without spam, comparing pages, and areas that are put away."""
import json
from datetime import date, timedelta
from unittest import mock

import httpx
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from core import backlinks, compare, crawler, overview, ubersuggest
from core.models import AppSettings, Client, Fix, Issue, Page, PageDaily, TrackedKeyword, UbersuggestAccount, UbersuggestLink
from core.tests import Base


class Redesign(Base):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.boss = User.objects.create_superuser("boss9", "b@test.com", "x")
        self.client.force_login(self.boss)
        if not self.site.client_id:
            self.site.client = Client.objects.create(name="Joe's")
            self.site.save()

    def link(self, **kw):
        UbersuggestAccount.objects.create(client_id="x", connected_at=timezone.now(), projects=[
            {"id": "p1", "domain": "joesauto.test", "brand": False, "keywords": 1, "whole_site": True, "locations": [{"lang": "en", "loc_id": 2840}],
             "competitors": ["rival.test"]}])
        return UbersuggestLink.objects.create(site=self.site, project_id="p1", **kw)

    def test_put_away_areas_are_gone_until_asked_for(self):
        s = AppSettings.load()
        s.areas_live = ["seo", "local", "crm", "data", "content", "email", "social", "success"]
        s.save()
        with override_settings(SHOW_RETIRED_AREAS=True):
            self.assertIn('href="/content/"', self.client.get("/").content.decode())
        with override_settings(SHOW_RETIRED_AREAS=False):
            page = self.client.get("/").content.decode()
            for gone in ("/content/", "/email/", "/social/", "/success/"):
                self.assertNotIn(f'href="{gone}"', page)
            for kept in ("/seo/", "/local/", "/crm/board/", "/data/"):
                self.assertIn(f'href="{kept}"', page)
            self.assertIn('href="/rankings/"', self.client.get("/seo/").content.decode())
            self.assertIn('href="/crm/contacts/"', self.client.get("/crm/board/").content.decode())

    def test_home_lists_what_is_waiting(self):
        self.assertContains(self.client.get("/"), "Nothing is waiting on you")
        p = Page.objects.create(site=self.site, url="https://joesauto.test/a/", status_code=200)
        Fix.objects.create(site=self.site, page=p, kind=Fix.TITLE, new_value="x")
        TrackedKeyword.objects.create(site=self.site, source="ubersuggest", keyword="brakes", loc_id=2840, language="en", state="ranked", position=4, previous=14, previous_known=True, seen_at=timezone.now())
        page = self.client.get("/")
        self.assertContains(page, "1 fix ready to approve")
        self.assertContains(page, "1, up 1")

    def test_a_client_whose_main_site_was_removed_stays_listed(self):
        Client.objects.filter(id=self.site.client_id).update(main_site=None, areas=["seo", "local"])
        self.assertContains(self.client.get("/local/"), f'/sites/{self.site.id}/')

    def test_page_history_shows_changes_nobody_signed_for(self):
        p = Page.objects.create(site=self.site, url="https://joesauto.test/a/", status_code=200)
        Fix.objects.create(site=self.site, page=p, kind=Fix.TITLE, new_value="x", status=Fix.VERIFIED, applied_at=timezone.now())
        self.assertContains(self.client.get(f"/pages/{p.id}/"), "Changes to this page")

    def test_rankings_page_shows_moves(self):
        for word, now, was in (("brakes", 4, 14), ("tires", 30, 8)):
            TrackedKeyword.objects.create(site=self.site, source="ubersuggest", keyword=word, loc_id=2840, language="en", state="ranked", position=now, previous=was, previous_known=True, seen_at=timezone.now())
        page = self.client.get("/rankings/")
        self.assertContains(page, "14 to 4")
        self.assertContains(page, "8 to 30")

    def test_link_farms_are_counted_not_listed(self):
        link = self.link()
        answers = {
            "backlinks_overview": {"domainAuthority": 12, "backlinks": 900, "refDomains": 40},
            "linking_domains": {"done": True, "linking_domains": [
                {"root_domain": "farm1.test", "url_from": "https://farm1.test/all/12/9.html", "title": "x", "domain_authority": 70},
                {"root_domain": "farm2.test", "url_from": "https://farm2.test/p", "title": "Boost your Google rankings with Premium PBN", "domain_authority": 80},
                {"root_domain": "n1.test", "url_from": "https://n1.test/same-long-path/x", "title": "t"}, {"root_domain": "n2.test", "url_from": "https://n2.test/same-long-path/x", "title": "t"},
                {"root_domain": "chamber.test", "url_from": "https://chamber.test/members", "url_to": "https://joesauto.test/", "title": "Members", "anchor": "Joe's", "gained": "2026-12-01"},
                {"root_domain": "bad.test", "url_from": "javascript:alert(1)", "title": "t"}]},
            "backlink_opportunity": {"done": True, "backlinks": [
                {"backlink": "https://farm1.test/all/3/4.html", "domain_authority": 90, "competitors_to": ["a"]},
                {"backlink": "https://news.test/best-shops", "domain_authority": 50, "competitors_to": ["a"]}]}}
        with mock.patch.object(ubersuggest, "call", side_effect=lambda tool, args=None, timeout=60: answers[tool]):
            backlinks.sync(link)
        link.refresh_from_db()
        self.assertEqual([r["site"] for r in link.links["new"]], ["chamber.test", "bad.test"])
        self.assertEqual(link.links["spam"], 4)
        self.assertEqual([r["site"] for r in link.links["worth"]], ["news.test"])
        page = self.client.get(f"/sites/{self.site.id}/links/")
        self.assertContains(page, "chamber.test")
        self.assertNotContains(page, "javascript:")
        self.assertNotContains(page, "farm1.test")

    def test_links_still_being_collected_keep_the_old_list(self):
        link = self.link(links={"new": [], "spam": 1}, links_at=timezone.now())
        with mock.patch.object(ubersuggest, "call", return_value={"done": False}), mock.patch.object(backlinks.time, "sleep"):
            from core.tasks_keywords import sync_site_links
            self.assertIn("still collecting", sync_site_links(link.id))
        link.refresh_from_db()
        self.assertEqual(link.links["spam"], 1)
        self.assertIn("still collecting", link.links_error)

    def test_comparing_reads_only_pages_that_allow_it(self):
        self.link()
        p = Page.objects.create(site=self.site, url="https://joesauto.test/brakes/", status_code=200, title="Brakes", word_count=100)
        serp = {"serpEntries": [
            {"url": "https://maps.test/", "type": "local_pack", "position": 1}, {"url": "https://open.test/b", "type": "organic", "position": 2, "title": "Open"},
            {"url": "https://joesauto.test/brakes/", "type": "organic", "position": 3}, {"url": "https://closed.test/b", "type": "organic", "position": 4},
            {"url": "https://blocked.test/b", "type": "organic", "position": 5}, {"url": "https://fourth.test/", "type": "organic", "position": 6}]}
        seen = []

        def web(req):
            seen.append(str(req.url))
            if req.url.path == "/robots.txt":
                return httpx.Response(200, text="User-agent: *\nDisallow: /" if req.url.host == "closed.test" else "")
            if req.url.host == "blocked.test":
                return httpx.Response(403)
            return httpx.Response(200, headers={"content-type": "text/html"}, text="<html><body><h2>Prices</h2><p>" + "word " * 800 + "</p><script>x</script></body></html>")
        with mock.patch.object(ubersuggest, "call", return_value=serp), mock.patch.object(crawler, "TRANSPORT", httpx.MockTransport(web)):
            self.client.post(f"/pages/{p.id}/compare/", {"phrase": "brake repair"})
            compare.run(p, "brake repair")
        p.refresh_from_db()
        self.assertEqual([s["domain"] for s in p.comparison["sites"]], ["open.test", "closed.test", "blocked.test"])
        self.assertEqual(p.comparison["position"], 3)
        self.assertNotIn("https://closed.test/b", seen)
        self.assertFalse(any("fourth" in u for u in seen))
        self.assertNotIn("word word", json.dumps(p.comparison))
        page = self.client.get(f"/pages/{p.id}/")
        self.assertContains(page, "asks tools not to read it")
        self.assertContains(page, "They say more")

    def test_words_changed_by_hand_are_checked_and_can_be_rolled_back(self):
        p = Page.objects.create(site=self.site, url="https://joesauto.test/brakes/", status_code=200, title="Brakes", meta_description="Old words", wp_object="post:4")
        self.client.post(f"/pages/{p.id}/words/", {"title": "W" * 150, "description": "Old words"})
        self.assertFalse(Fix.objects.exists(), "a title far too wide isn't sent")
        self.client.post(f"/pages/{p.id}/words/", {"title": "Brake Repair in Tioga, PA | Joe's Auto", "description": "Old words"})
        fix = Fix.objects.get()
        self.assertEqual((fix.kind, fix.old_value, fix.decided_by, fix.decided_user), (Fix.TITLE, "Brakes", "manual", self.boss))
        self.assertContains(self.client.get(f"/pages/{p.id}/"), "Changes to this page")
        gone = Page.objects.create(site=self.site, url="https://joesauto.test/gone/", status_code=404)
        self.client.post(f"/pages/{gone.id}/words/", {"title": "Something new here", "description": ""})
        self.assertEqual(Fix.objects.count(), 1)

    def test_overview_shows_clicks_by_week_and_what_to_do(self):
        last = date.today() - timedelta(days=3)
        p = Page.objects.create(site=self.site, url="https://joesauto.test/brakes/", status_code=200)
        for d in range(56):
            PageDaily.objects.create(site=self.site, url=p.url, date=last - timedelta(days=d), clicks=5 if d < 28 else 2)
        Issue.objects.create(site=self.site, page=p, code="title_missing", severity=Issue.CRITICAL, title="No title", rule="google.title-links")
        c = overview.weekly_clicks(self.site)
        self.assertEqual((len(c["bars"]), c["last"]["n"], c["first"]["n"]), (8, 35, 14))
        self.assertEqual(overview.moved_pages(self.site)[0]["d"], 84)
        page = self.client.get(f"/sites/{self.site.id}/")
        self.assertContains(page, "Do these next")
        self.assertContains(page, "code=title_missing")

    def test_every_scheduled_job_exists_in_the_worker(self):
        """The worker only loads each app's tasks.py. A job defined elsewhere is silently dropped unless tasks.py imports it."""
        import subprocess
        import sys

        from django.conf import settings
        code = ("import importlib, django; django.setup()\nfrom queryrocket.celery import app\nfrom django.conf import settings\n"
                "for a in settings.INSTALLED_APPS:\n    try: importlib.import_module(a.split('.apps')[0] + '.tasks')\n    except ModuleNotFoundError: pass\n"
                "print([j['task'] for j in settings.CELERY_BEAT_SCHEDULE.values() if j['task'] not in app.tasks])")
        import os
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=settings.BASE_DIR,
                             env={**os.environ, "DJANGO_SETTINGS_MODULE": "queryrocket.settings", "DJANGO_DEBUG": "True", "SHOW_RETIRED_AREAS": "true"})
        self.assertEqual(out.stdout.strip(), "[]", out.stderr[-400:])
