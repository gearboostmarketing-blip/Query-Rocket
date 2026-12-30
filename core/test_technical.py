"""Technical fixes: written by code, sent to the plugin, checked on the live site; what's left gets steps."""
from unittest import mock

import httpx
from django.contrib.auth.models import User
from django.utils import timezone

from core import connector, coverage, crawler, fixer, technical
from core.crypto import encrypt
from core.models import Fix, Issue, Page, SiteConnector
from core.tests import Base


class Technical(Base):
    def setUp(self):
        super().setUp()
        self.site.pages.all().delete()
        self.site.issues.all().delete()
        self.site.fixes.all().delete()
        self.conn, _ = SiteConnector.objects.update_or_create(site=self.site, defaults={"secret_enc": encrypt("k"), "plugin_version": "1.9.0", "last_error": "", "last_ok_at": timezone.now()})
        self.site.refresh_from_db()
        p = mock.patch("core.ai.ai_enabled", return_value=False)
        p.start()
        self.addCleanup(p.stop)
        self.client.force_login(User.objects.create_superuser("t9", "t@x.test", "x"))

    def page(self, path, code, **kw):
        kw = {"status_code": 200, "title": "Brake repair in Tioga", "wp_object": "post:5", **kw}
        p = Page.objects.create(site=self.site, url="https://joesauto.test" + path, **kw)
        Issue.objects.create(site=self.site, page=p, code=code, severity=Issue.WARNING, title=code, rule="google.links")
        return p

    def web(self, answers):
        def go(req):
            a = answers.get(str(req.url).split("?")[0])
            return a if a is not None else httpx.Response(404)
        return mock.patch.object(crawler, "TRANSPORT", httpx.MockTransport(go))

    def test_every_technical_issue_gets_a_fix_without_ai(self):
        self.site.tech = {"ai_bots_blocked": ["GPTBot"]}
        self.site.save()
        self.page("/", "llms_missing", meta_description="We fix cars.")
        self.page("/h/", "h1_missing", headings=[{"level": 2, "text": "Menu"}, {"level": 2, "text": "Brake repair done right"}])
        self.page("/m/", "h1_multiple", h1s=["One", "Two"])
        self.page("/s/", "mixed_content", mixed_content=["http://joesauto.test/a.jpg", "http://dead.test/b.jpg"])
        self.page("/j/", "schema_invalid")
        self.page("/r/", "redirect_in_sitemap", in_sitemap=True, status_code=301, redirect_to="https://joesauto.test/h/")
        self.page("/b/", "robots_blocked_in_sitemap", in_sitemap=True)
        self.page("/gone/", "http_error", in_sitemap=True, status_code=404)
        self.page("/c/", "canonical_missing")
        self.page("/ai/", "ai_bots_blocked")
        with self.web({"https://joesauto.test/a.jpg": httpx.Response(200)}):
            fixer.generate_fixes(self.site, asked=True)
        made = {f.page.path: f for f in self.site.fixes.all()}
        self.assertEqual(len(made), 10, {k: v.kind for k, v in made.items()})
        self.assertEqual({f.status for f in made.values()}, {Fix.PROPOSED})
        self.assertEqual(made["/h/"].new_value, "Brake repair done right")
        self.assertEqual(made["/s/"].new_value, "https://joesauto.test/a.jpg")
        self.assertEqual(technical.payload(made["/s/"]), {"value": "http://joesauto.test/a.jpg"})
        self.assertEqual(made["/gone/"].kind, Fix.SITEMAP_OUT)
        self.assertIn("(https://joesauto.test/h/)", made["/"].new_value)
        self.assertNotIn("/gone/", made["/"].new_value)
        self.assertEqual({i.state for i in coverage.explain(self.site)}, {"waiting"})
        page = self.client.get(f"/sites/{self.site.id}/fixes/")
        self.assertContains(page, "Leave it out of the sitemap")
        with mock.patch("core.views_fixes.after_approval"):
            from django.urls import reverse
            self.client.post(reverse("fixes_bulk_approve", args=[self.site.id]))
        left = set(self.site.fixes.filter(status=Fix.PROPOSED).values_list("kind", flat=True))
        self.assertEqual(left, {Fix.HEADING, Fix.AI_BOTS}, "changes that can surprise someone aren't approved in bulk")

    def test_an_old_plugin_asks_for_the_update(self):
        self.conn.plugin_version = "1.8.0"
        self.conn.save()
        self.site.refresh_from_db()
        p = self.page("/m/", "h1_multiple", h1s=["One", "Two"])
        fixer.generate_fixes(self.site, asked=True)
        self.assertFalse(self.site.fixes.exists())
        todo = self.client.get(f"/sites/{self.site.id}/fixes/?tab=byhand")
        self.assertContains(todo, "update Query Rocket Connector to 1.9.0")
        fix = Fix.objects.create(site=self.site, page=p, kind=Fix.HEADING, new_value="One", source_issue="h1_multiple", status=Fix.APPROVED)
        with self.assertRaisesMessage(connector.ConnectorError, "1.9.0"):
            connector.apply(fix)

    def test_nothing_to_use_becomes_steps(self):
        self.page("/h/", "h1_missing")
        fixer.generate_fixes(self.site, asked=True)
        i = coverage.explain(self.site)[0]
        self.assertEqual(i.state, "person")
        self.assertContains(self.client.get(f"/sites/{self.site.id}/fixes/?tab=byhand"), "Add one in the page builder")

    def test_a_person_picks_and_the_app_does_it(self):
        self.page("/thanks/", "noindex_in_sitemap", in_sitemap=True, meta_robots="noindex")
        issue = self.site.issues.get()
        todo = self.client.get(f"/sites/{self.site.id}/fixes/?tab=byhand")
        self.assertContains(todo, "Show it on Google")
        self.assertContains(todo, "Take it out of the sitemap")
        self.client.post(f"/issues/{issue.id}/choose/", {"kind": "title"})
        self.assertFalse(self.site.fixes.exists())
        with mock.patch("core.views_fixes.after_approval", return_value=True) as sent:
            self.client.post(f"/issues/{issue.id}/choose/", {"kind": "sitemap_out"})
            self.client.post(f"/issues/{issue.id}/choose/", {"kind": "sitemap_out"})
        self.assertEqual(sent.call_count, 1)
        self.assertEqual(self.site.fixes.get().kind, Fix.SITEMAP_OUT)
        self.assertEqual(coverage.explain(self.site)[0].state, "live")
        self.assertNotContains(self.client.get(f"/sites/{self.site.id}/fixes/?tab=byhand"), "Show it on Google")

    @mock.patch("core.plugin_fetch.live_transport", return_value=None)
    def test_live_checks(self, _):
        p = Page.objects.create(site=self.site, url="https://joesauto.test/a/", status_code=200)
        html = lambda s: httpx.Response(200, headers={"content-type": "text/html"}, text=f"<html><head></head><body>{s}</body></html>")  # noqa: E731
        fix = lambda kind, value="x", **kw: Fix(site=self.site, page=p, kind=kind, new_value=value, **kw)  # noqa: E731
        good = [(Fix.HEADING, "One", "<h1>One</h1><h2>Two</h2>", "<h1>One</h1><h1>Two</h1>"),
                (Fix.HTTPS, "https://x.test/a.jpg", '<img src="https://x.test/a.jpg">', '<img src="http://x.test/a.jpg">'),
                (Fix.SCHEMA_CLEAN, "x", '<script type="application/ld+json">{"a":1}</script>', '<script type="application/ld+json">{"a":1,}</script>'),
                (Fix.INDEX, "index", "ok", '<meta name="robots" content="noindex">')]
        for kind, value, yes, no in good:
            for body, want in ((yes, True), (no, False)):
                with mock.patch.object(connector, "TRANSPORT", httpx.MockTransport(lambda r, b=body: html(b))):
                    self.assertEqual(connector.verify(fix(kind, value)), want, (kind, want))
        for listed, want in (("https://joesauto.test/b/", True), ("https://joesauto.test/a/", False)):
            sm = httpx.Response(200, text=f"<urlset><url><loc>{listed}</loc></url></urlset>")
            with self.web({"https://joesauto.test/sitemap_index.xml": sm}):
                self.assertEqual(connector.verify(fix(Fix.SITEMAP_OUT)), want)
        robots = "User-agent: GPTBot\nDisallow: /"
        for text, want in ((robots, False), ("User-agent: *\nDisallow:", True)):
            with mock.patch.object(connector, "TRANSPORT", httpx.MockTransport(lambda r, t=text: httpx.Response(200, text=t))):
                self.assertEqual(connector.verify(fix(Fix.AI_BOTS, "GPTBot")), want)
