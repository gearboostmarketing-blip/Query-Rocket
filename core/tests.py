"""Query Rocket test suite. Run with:  python manage.py test core
Everything external (client sites, Google, Anthropic, WordPress) is simulated, so tests run offline in seconds.
"""
import base64
import hashlib
import hmac
import json
import re
from datetime import date, timedelta
from unittest import mock

import httpx
from django.contrib.auth.models import User
from django.core.cache import cache
from django.conf import settings as settings_mod
from django.test import TestCase, override_settings
from django.utils import timezone

from core import ai, ai_fix, connector, crawler, google
from core.analyzer import extract, normalize_url
from core.crypto import encrypt
from core.models import (Autopilot, CrawlRun, Fix, GoogleAccount, GoogleLink, PageDaily,
                         Site, SiteConnector)
from core.serp_width import description_width, title_width
from core.validators import failures, validate

BASE = "https://joesauto.test"

# ------------------------------------------------------------------ a fake client website

SITE = {
    "/": """<html><head><title>Joe's Auto Repair | Brake, Oil &amp; Engine Repair in Kinston NC | Family Owned Since 1985</title>
        <meta name="description" content="Joe's Auto fixes cars in Kinston."><link rel="canonical" href="https://joesauto.test/">
        <script type="application/ld+json">{"@context":"https://schema.org","@type":"Organization","name":"Joe's"}</script>
        <meta name="generator" content="Rank Math PRO"></head>
        <body><header><nav><a href="/services/">Services</a><a href="/about/">About</a><a href="/missing/">Old</a></nav></header>
        <main><h1>Joe's Auto Repair</h1><p>Family owned auto repair shop in Kinston, NC since 1985. We do brakes, oil changes,
        and engine diagnostics. Call 252-555-0101. 100 Main St, Kinston NC.</p>
        <img src="/wp-content/uploads/shop.jpg"><img src="/b.jpg" alt="Shop front"><a href="/brakes/">Brakes</a></main>
        <footer>Joe's Auto Repair, 100 Main St, Kinston NC 28501. Mon-Fri 8-5. 252-555-0101</footer></body></html>""",
    "/services/": """<html><head><title>Services</title><meta name="description" content="Joe's Auto fixes cars in Kinston.">
        <link rel="canonical" href="https://joesauto.test/services/"></head><body><main><h1>Services</h1><h1>More</h1>
        <p>Brakes and oil.</p><a href="/brakes/">brakes</a></main></body></html>""",
    "/about/": """<html><head><title>About Joe's Auto Repair in Kinston</title><meta name="robots" content="noindex"></head>
        <body><main><p>Since 1985.</p></main></body></html>""",
    "/brakes/": """<html><head><title>Brake Repair Kinston NC | Joe's Auto</title>
        <meta name="description" content="Brake pads, rotors, and inspections in Kinston."><link rel="canonical" href="https://joesauto.test/brakes/">
        </head><body><main><h1>Brake repair</h1><p>We replace pads and rotors.</p></main></body></html>""",
    "/orphan/": "<html><head><title>Hidden page</title></head><body><main><h1>Orphan</h1></main></body></html>",
}
SITEMAP = "<urlset>" + "".join(f"<url><loc>{BASE}{p}</loc></url>" for p in ("/", "/about/", "/orphan/", "/brakes/")) + "</urlset>"


def site_handler(req):
    path = req.url.path
    if path == "/robots.txt":
        return httpx.Response(200, text=f"User-agent: *\nAllow: /\nSitemap: {BASE}/sitemap.xml\n")
    if path == "/sitemap.xml":
        return httpx.Response(200, text=SITEMAP)
    if path == "/old-brakes/":
        return httpx.Response(301, headers={"location": f"{BASE}/brakes/"})
    if path == "/away/":
        return httpx.Response(301, headers={"location": "https://partner.test/page/"})
    if path in SITE:
        return httpx.Response(200, text=SITE[path], headers={"content-type": "text/html; charset=utf-8"})
    return httpx.Response(404, text="Not found", headers={"content-type": "text/html"})


PROFILE = {
    "business_name": "Joe's Auto Repair", "business_type": "auto repair shop", "schema_type": "AutoRepair",
    "is_local_business": True, "services": ["Brakes", "Oil changes"], "service_areas": ["Kinston"],
    "phone": "252-555-0101", "address": "100 Main St, Kinston NC 28501", "hours": "Mon-Fri 8-5", "confidence": "high",
}


def fake_ai(model, system, prompt, tool, max_tokens=0):
    text = prompt if isinstance(prompt, str) else " ".join(b.get("text", "") for b in prompt if b.get("type") == "text")
    name = tool["name"]
    if name == "save_business_profile":
        return dict(PROFILE)
    if name == "save_page_classifications":
        ids = [int(x) for x in re.findall(r'"id": (\d+)', text)]
        return {"pages": [{"id": i, "page_type": "service", "topic": "brake repair", "intent": "local",
                           "suggested_focus_query": "brake repair kinston"} for i in ids]}
    if name == "propose_fix":
        url = re.search(r'"url": "([^"]+)"', text).group(1)
        slug = url.rstrip("/").rsplit("/", 1)[-1].replace("joesauto.test", "home").title()
        if "new HTML <title>" in text:
            if "previous attempt failed" not in text and "Services" in slug:
                return {"value": "Joe's Auto Repair | Brake Repair, Oil Changes, Engine Diagnostics and Inspections in Kinston NC",
                        "rationale": "too long on purpose", "rules_cited": ["google.title-links"], "confidence": 0.85}
            return {"value": f"{slug} Auto Repair in Kinston, NC | Joe's Auto Repair", "rationale": "Clear and local.",
                    "rules_cited": ["google.title-links"], "confidence": 0.85}
        if "meta description" in text:
            return {"value": f"{slug}: family owned auto repair in Kinston, NC for brakes, oil changes, and engine diagnostics. Call 252-555-0101.",
                    "rationale": "Summarizes the page.", "rules_cited": ["google.snippets"], "confidence": 0.8}
        if "alt text" in text:
            return {"value": "Mechanic inspecting brake rotors in the shop", "rationale": "Describes the photo.",
                    "rules_cited": ["google.images"], "confidence": 0.9}
        if "Broken link" in text:
            return {"value": f"{BASE}/brakes/", "rationale": "Closest live page.", "rules_cited": ["google.links"], "confidence": 0.8}
    if name == "review_fix":
        if "Proposed value: Orphan" in text:
            return {"decision": "reject", "reason": "Page is too thin to justify this."}
        return {"decision": "approve", "reason": "Accurate and within limits."}
    raise AssertionError(f"unexpected tool {name}")


@override_settings(STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                            "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
class Base(TestCase):
    def setUp(self):
        # Run background jobs instantly inside the test instead of sending them to the real queue.
        from queryrocket.celery import app as celery_app
        self.addCleanup(setattr, celery_app.conf, "task_always_eager", celery_app.conf.task_always_eager)
        celery_app.conf.task_always_eager = True
        cache.clear()
        crawler.TRANSPORT = httpx.MockTransport(site_handler)
        self.site = Site.objects.create(name="Joe's Auto", url=f"{BASE}/")

    def tearDown(self):
        crawler.TRANSPORT = None
        connector.TRANSPORT = None
        google.TRANSPORT = None

    def crawl(self, with_ai=True, write_fixes=False):
        """write_fixes: also run the fix writer that follows every crawl (off by default so tests control it)."""
        from contextlib import ExitStack
        from core import tasks
        from core.tasks import crawl_site
        run = CrawlRun.objects.create(site=self.site)
        with ExitStack() as stack:
            stack.enter_context(override_settings(ANTHROPIC_API_KEY="test" if with_ai else "", CRAWL_DELAY_SECONDS=0))
            stack.enter_context(mock.patch.object(ai, "_call_tool", fake_ai))
            stack.enter_context(mock.patch.object(ai_fix, "_call_tool", fake_ai))
            if not write_fixes:
                stack.enter_context(mock.patch.object(tasks.generate_site_fixes, "delay"))
            crawl_site.apply(args=[run.id])
        run.refresh_from_db()
        self.site.refresh_from_db()
        return run


# ------------------------------------------------------------------ measuring and parsing

class MeasuringTests(TestCase):
    def test_pixel_widths(self):
        self.assertLess(title_width("Brake Repair in Kinston, NC | Joe's Auto Repair"), 580)
        self.assertGreater(title_width("W" * 40), 580)
        self.assertGreater(description_width("x" * 200), 920 * 0.8)

    def test_normalize_url(self):
        self.assertEqual(normalize_url("/a//b/?utm=1#x", "https://Site.test/"), "https://site.test/a/b/")
        self.assertIsNone(normalize_url("mailto:joe@x.com"))
        self.assertIsNone(normalize_url("javascript:alert(1)"))

    def test_extract(self):
        d = extract(SITE["/"], f"{BASE}/", "joesauto.test")
        self.assertIn("Joe's Auto Repair", d["title"])
        self.assertEqual(d["canonical"], f"{BASE}/")
        self.assertEqual(d["h1s"], ["Joe's Auto Repair"])
        self.assertEqual(len(d["images_missing_alt"]), 1)
        self.assertEqual(d["schema_types"], ["Organization"])
        self.assertEqual(d["seo_plugin"], "Rank Math")
        self.assertIn(f"{BASE}/brakes/", [l["url"] for l in d["internal_links"]])
        self.assertIn("252-555-0101", d["footer_text"])


# ------------------------------------------------------------------ crawl pipeline

class CrawlTests(Base):
    def test_full_crawl_finds_expected_issues(self):
        run = self.crawl()
        self.assertEqual(run.status, "done", run.error)
        self.assertTrue(run.ai_used)
        urls = set(self.site.pages.values_list("url", flat=True))
        self.assertTrue({f"{BASE}/", f"{BASE}/services/", f"{BASE}/missing/", f"{BASE}/orphan/"} <= urls)
        self.assertEqual(self.site.pages.get(url=f"{BASE}/").page_type, "home")
        self.assertEqual(self.site.profile["business_name"], "Joe's Auto Repair")
        codes = set(self.site.issues.values_list("code", flat=True))
        for expected in ("http_error", "links_broken", "noindex_in_sitemap", "orphan", "img_alt_missing",
                         "title_too_wide", "meta_duplicate", "h1_multiple", "local_schema_missing", "meta_missing"):
            self.assertIn(expected, codes)
        self.assertFalse(self.site.issues.filter(code="orphan", page__url=f"{BASE}/").exists())

    def test_crawl_without_ai_uses_rules(self):
        run = self.crawl(with_ai=False)
        self.assertEqual(run.status, "done")
        self.assertFalse(run.ai_used)
        self.assertEqual(self.site.pages.get(url=f"{BASE}/about/").page_type, "about")

    def test_site_down_keeps_last_good_data(self):
        self.crawl()
        before = self.site.pages.count()
        crawler.TRANSPORT = httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("down")))
        run = self.crawl()
        self.assertEqual(run.status, "failed")
        self.assertIn("Existing data was kept", run.error)
        self.assertEqual(self.site.pages.count(), before)

    def test_confirmed_profile_is_never_overwritten(self):
        self.site.profile = {**PROFILE, "business_name": "Joe's Garage"}
        self.site.profile_confirmed = True
        self.site.save()
        self.crawl()
        self.assertEqual(self.site.profile["business_name"], "Joe's Garage")


# ------------------------------------------------------------------ validators

class ValidatorTests(TestCase):
    ctx = {"profile": PROFILE, "content": "family owned since 1985 brakes oil kinston", "title_now": "Old",
           "other_titles": ["Brake Repair Kinston NC | Joe's Auto"], "other_metas": [], "footer": "252-555-0101 100 Main St"}

    def fails(self, kind, value, **extra):
        return [c["check"] for c in failures(validate(kind, value, {**self.ctx, **extra}))]

    def test_title_rules(self):
        self.assertEqual(self.fails("title", "Brake Repair in Kinston, NC | Joe's Auto Repair"), [])
        self.assertTrue(any("Fits in Google" in f for f in self.fails("title", "W" * 70)))
        self.assertTrue(any("Unique" in f for f in self.fails("title", "Brake Repair Kinston NC | Joe's Auto")))
        self.assertTrue(any("number" in f for f in self.fails("title", "Brake Repair in Kinston Since 1972 | Joe's")))
        self.assertTrue(any("claims" in f for f in self.fails("title", "Best Brake Repair in Kinston | Joe's Auto")))
        self.assertTrue(any("stuffing" in f for f in self.fails("title", "Brakes Kinston Brakes Kinston Brakes Kinston")))

    def test_alt_rules(self):
        self.assertEqual(self.fails("image_alt", "Mechanic replacing brake pads"), [])
        self.assertTrue(self.fails("image_alt", "Image of a car"))
        self.assertTrue(self.fails("image_alt", "IMG_4032.jpg"))

    def test_schema_must_match_visible_content(self):
        good = json.dumps({"@context": "https://schema.org", "@type": "AutoRepair", "name": "Joe's Auto Repair",
                           "telephone": "252-555-0101", "address": {"@type": "PostalAddress", "streetAddress": "100 Main St"}})
        self.assertEqual(self.fails("schema_local_business", good, profile_confirmed=True), [])
        bad = json.dumps({"@context": "https://schema.org", "@type": "AutoRepair", "name": "Joe's Auto Repair", "telephone": "919-000-1234"})
        self.assertTrue(any("Phone" in f for f in self.fails("schema_local_business", bad, profile_confirmed=True)))


# ------------------------------------------------------------------ fix engine

class FixEngineTests(Base):
    def generate(self):
        from core.fixer import generate_fixes
        with override_settings(ANTHROPIC_API_KEY="test"), mock.patch.object(ai_fix, "_call_tool", fake_ai):
            return generate_fixes(self.site)

    def test_generate_fixes(self):
        self.crawl()
        self.site.profile_confirmed = True
        self.site.save()
        result = self.generate()
        self.assertGreater(result["created"], 3)
        titles = list(Fix.objects.filter(kind="title").exclude(status="rejected").values_list("new_value", flat=True))
        self.assertEqual(len(titles), len(set(t.lower() for t in titles)), "two pages got the same title")
        self.assertTrue(all(title_width(t) <= 580 for t in titles))
        self.assertTrue(Fix.objects.filter(kind="schema_local_business").exists())
        self.assertTrue(Fix.objects.filter(kind="broken_link", new_value=f"{BASE}/brakes/").exists())
        rejected = Fix.objects.filter(status="rejected", decided_by="reviewer")
        self.assertTrue(rejected.exists(), "the reviewer's veto wasn't recorded")
        self.assertEqual(Fix.objects.get(kind="title", page__url=f"{BASE}/").risk, "approval", "homepage must need approval")
        self.assertEqual(self.generate()["created"], 0, "a second run duplicated open fixes")

    def test_pinned_and_noindex_pages_are_skipped(self):
        self.crawl()
        self.site.pages.filter(url=f"{BASE}/services/").update(pinned=True)
        self.generate()
        self.assertFalse(Fix.objects.filter(page__url=f"{BASE}/services/").exists())
        self.assertFalse(Fix.objects.filter(page__url=f"{BASE}/about/").exists())


# ------------------------------------------------------------------ Google data

def google_handler(req):
    u = str(req.url)
    if "oauth2.googleapis.com/token" in u:
        return httpx.Response(200, json={"access_token": "at", "expires_in": 3600})
    if u.endswith("/webmasters/v3/sites"):
        return httpx.Response(200, json={"siteEntry": [{"siteUrl": "sc-domain:joesauto.test", "permissionLevel": "siteOwner"}]})
    if "searchAnalytics" in u:
        body = json.loads(req.content)
        if body["dimensions"] == ["page", "date"]:
            start, end = date.fromisoformat(body["startDate"]), date.fromisoformat(body["endDate"])
            rows, d = [], start
            while d <= end:
                rows.append({"keys": [f"{BASE}/brakes/?utm_source=x", d.isoformat()], "clicks": 2, "impressions": 40, "position": 7})
                rows.append({"keys": [f"{BASE}/brakes/", d.isoformat()], "clicks": 1, "impressions": 10, "position": 9})
                d += timedelta(days=1)
            return httpx.Response(200, json={"rows": rows})
        return httpx.Response(200, json={"rows": [
            {"keys": [f"{BASE}/brakes/", "brake repair kinston"], "clicks": 12, "impressions": 640, "position": 7.2},
            {"keys": [f"{BASE}/", "joes auto"], "clicks": 50, "impressions": 90, "position": 1.1}]})
    if "accountSummaries" in u:
        return httpx.Response(200, json={"accountSummaries": [{"displayName": "GearBoost", "propertySummaries": [
            {"property": "properties/9", "displayName": "Other client"}, {"property": "properties/1", "displayName": "Joes"}]}]})
    if u.endswith("/properties/1/dataStreams"):
        return httpx.Response(200, json={"dataStreams": [{"type": "WEB_DATA_STREAM", "webStreamData": {"defaultUri": "https://www.joesauto.test"}}]})
    if u.endswith("/dataStreams"):
        return httpx.Response(200, json={"dataStreams": [{"webStreamData": {"defaultUri": "https://other.test"}}]})
    if ":runReport" in u:
        rows = [{"dimensionValues": [{"value": (date.today() - timedelta(days=i)).strftime("%Y%m%d")}, {"value": "/brakes/?gclid=1"}],
                 "metricValues": [{"value": "5"}, {"value": "3"}, {"value": "1"}]} for i in range(1, 30)]
        return httpx.Response(200, json={"rows": rows, "rowCount": len(rows)})
    return httpx.Response(404, text="nope")


class GoogleTests(Base):
    def test_sync_and_metrics(self):
        from core import metrics
        from core.tasks_google import sync_site_google
        google.TRANSPORT = httpx.MockTransport(google_handler)
        acct = google.save_account("jared@test.com", "rt", "at", 3600)
        GoogleLink.objects.create(site=self.site, account=acct, gsc_property="sc-domain:joesauto.test", ga4_property="properties/1")
        self.assertEqual(sync_site_google.apply(args=[self.site.id]).result, "ok")
        day = PageDaily.objects.filter(site=self.site).first()
        self.assertEqual((day.clicks, day.impressions), (3, 50), "tracking-parameter URLs weren't merged")
        self.assertEqual([w.query for w in metrics.closest_wins(self.site)], ["brake repair kinston"])
        self.assertGreater(metrics.site_summary(self.site)["ga"]["sessions"], 0)

    def test_connecting_links_and_syncs_every_site(self):
        from core.tasks_google import autolink_sites
        google.TRANSPORT = httpx.MockTransport(google_handler)
        acct = google.save_account("jared@test.com", "rt", "at", 3600)
        other = Site.objects.create(name="No Google", url="https://nogoogle.test/")
        autolink_sites.apply(args=[acct.id])
        link = GoogleLink.objects.get(site=self.site)
        self.assertEqual((link.gsc_property, link.ga4_property), ("sc-domain:joesauto.test", "properties/1"))
        self.assertIsNotNone(link.last_synced_at, link.last_error)
        self.assertTrue(PageDaily.objects.filter(site=self.site).exists())
        self.assertIn("No Search Console or GA4 property", GoogleLink.objects.get(site=other).last_error)

    def test_www_and_http_search_console_urls_match_the_site(self):
        from core.tasks_google import _site_url
        norm = _site_url(self.site)
        self.assertEqual(norm("http://www.joesauto.test/brakes/"), f"{BASE}/brakes/")
        self.assertEqual(norm("https://elsewhere.test/x/"), "https://elsewhere.test/x/")

    def test_empty_search_console_is_reported_not_silent(self):
        from core.tasks_google import sync_site_google
        def empty(req):
            if "searchAnalytics" in str(req.url):
                return httpx.Response(200, json={})
            return google_handler(req)
        google.TRANSPORT = httpx.MockTransport(empty)
        acct = google.save_account("jared@test.com", "rt", "at", 3600)
        link = GoogleLink.objects.create(site=self.site, account=acct, gsc_property="sc-domain:joesauto.test")
        sync_site_google.apply(args=[self.site.id])
        link.refresh_from_db()
        self.assertIn("returned no data", link.last_error)

    def test_revoked_google_access_is_reported(self):
        from core.tasks_google import sync_site_google
        google.TRANSPORT = httpx.MockTransport(lambda r: httpx.Response(400, json={"error": "invalid_grant"}))
        acct = GoogleAccount.objects.create(email="x@test.com", refresh_token_enc=encrypt("rt"))
        link = GoogleLink.objects.create(site=self.site, account=acct, gsc_property="sc-domain:joesauto.test")
        sync_site_google.apply(args=[self.site.id])
        link.refresh_from_db()
        self.assertIn("Reconnect", link.last_error)


# ------------------------------------------------------------------ WordPress connector

SECRET = "wp-secret-123"


class FakeWordPress:
    def __init__(self):
        self.fields = {"title": {}, "desc": {}, "focus": {}}
        self.alts, self.schema, self.changes = {}, {}, []
        self.noindex = set()
        self.version = "1.1.0"
        self.redirects, self.links, self.canonical = {}, {}, {}

    def handler(self, req):
        u = str(req.url)
        if "query-rocket/v1" not in u:
            if req.url.path in self.redirects:
                return httpx.Response(301, headers={"location": self.redirects[req.url.path]})
            return self.render(req.url.path)
        route = re.search(r"(/query-rocket/v1/\w+)", u).group(1)
        payload = f"{req.headers['x-qr-timestamp']}\n{req.method}\n{route}\n{hashlib.sha256(req.content).hexdigest()}"
        if not hmac.compare_digest(hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest(), req.headers["x-qr-signature"]):
            return httpx.Response(401, json={"message": "Bad signature."})
        body = json.loads(req.content) if req.content else {}
        path = lambda x: re.sub(r"^https?://[^/]+", "", x) or "/"
        if route.endswith("status"):
            return httpx.Response(200, json={"seo_plugin": "rankmath", "plugin_version": self.version, "wp_version": "6.8"})
        if route.endswith("pages"):
            return httpx.Response(200, json={"pages": [{
                "url": x, "object": "post:1", "supported": True, "modified_gmt": "2025-01-01 00:00:00",
                "title_raw": self.fields["title"].get(path(x), ""), "description_raw": self.fields["desc"].get(path(x), ""),
                "focus_keyword": self.fields["focus"].get(path(x), "")} for x in body["urls"]]})
        if route.endswith("apply"):
            p, k = path(body["url"]), body["kind"]
            f = {"title": "title", "meta_description": "desc", "focus_keyword": "focus"}.get(k)
            if f:
                if "expected_old" in body and body["expected_old"] != self.fields[f].get(p, ""):
                    return httpx.Response(409, json={"message": "changed"})
                old = self.fields[f].get(p, "")
                self.fields[f][p] = body["value"]
            elif k == "image_alt":
                old = self.alts.get(body["target"], "")
                self.alts[body["target"]] = body["value"]
            elif k == "schema_local_business":
                old = self.schema.get(p, "")
                self.schema[p] = body["value"]
            elif k == "noindex":
                old = ""
                self.noindex.add(p)
            elif k == "redirect_301":
                old = ""
                self.redirects[p] = body["value"]
            elif k == "internal_link":
                old = ""
                self.links.setdefault(p, []).append((body["value"], body["target"]))
            elif k == "redirected_link":
                old = ""
                self.links.setdefault(p, []).append(("Brakes", body["value"]))
            elif k == "canonical":
                old = self.canonical.get(p, "")
                self.canonical[p] = body["value"]
            else:
                return httpx.Response(422, json={"message": "The link isn't in this page's editable content."})
            self.changes.append((k, p, body.get("target"), old))
            return httpx.Response(200, json={"ok": True, "change_id": len(self.changes)})
        if route.endswith("rollback"):
            k, p, target, old = self.changes[body["change_id"] - 1]
            if k in ("title", "meta_description", "focus_keyword"):
                self.fields[{"title": "title", "meta_description": "desc", "focus_keyword": "focus"}[k]][p] = old
            if k == "noindex":
                self.noindex.discard(p)
            if k == "redirect_301":
                self.redirects.pop(p, None)
            if k in ("internal_link", "redirected_link"):
                self.links.pop(p, None)
            return httpx.Response(200, json={"ok": True})

    def render(self, p):
        title = self.fields["title"].get(p) or "Old title"
        desc = self.fields["desc"].get(p, "")
        schema = f'<script type="application/ld+json">{self.schema[p]}</script>' if self.schema.get(p) else ""
        alt = self.alts.get(f"{BASE}/wp-content/uploads/shop.jpg", "")
        robots = '<meta name="robots" content="noindex, follow">' if p in self.noindex else ""
        canon = f'<link rel="canonical" href="{self.canonical[p]}">' if p in self.canonical else ""
        links = "".join(f'<a href="{u}">{t}</a>' for t, u in self.links.get(p, []))
        return httpx.Response(200, text=f'<html><head><title>{title}</title><meta name="description" content="{desc}">{robots}{schema}{canon}</head>'
                                        f'<body><img src="data:," data-src="/wp-content/uploads/shop-300x200.jpg" alt="{alt}"><p>{links}</p></body></html>',
                              headers={"content-type": "text/html"})


class ConnectorTests(Base):
    def setUp(self):
        super().setUp()
        self.crawl()
        self.wp = FakeWordPress()
        connector.TRANSPORT = httpx.MockTransport(self.wp.handler)
        SiteConnector.objects.create(site=self.site, secret_enc=encrypt(SECRET))
        self.site.refresh_from_db()
        self.assertTrue(connector.test_connection(self.site))
        connector.sync_wp_pages(self.site)
        self.ok = [{"check": "x", "ok": True, "hard": True}]

    def fix(self, kind, path="/brakes/", **kw):
        page = self.site.pages.get(url=f"{BASE}{path}")
        return Fix.objects.create(site=self.site, page=page, kind=kind, validation=self.ok, status="approved", decided_by="you", **kw)

    def test_signature_matches_php_plugin(self):
        body = b'{"fix_id": "7", "kind": "title", "value": "Auto Repair in Kinston, NC | Joe\'s"}'
        # Same inputs produced this value in PHP 8.3 with hash_hmac() in the plugin's qr_verify_request().
        self.assertEqual(connector.sign("s3cr3t-key", "1790000000", "post", "/query-rocket/v1/apply", body),
                         "d095d0edf788aa92daec3b6196a7df315cb53573c546d8c3e4675b11cdd74b10")

    def test_apply_verify_rollback(self):
        from core.views_fixes import after_approval
        title = self.fix("title", new_value="Brake Repair in Kinston, NC | Joe's Auto Repair")
        alt = self.fix("image_alt", path="/", target=f"{BASE}/wp-content/uploads/shop.jpg", new_value="Front of the shop")
        schema = self.fix("schema_local_business", path="/", new_value=json.dumps({"@type": "AutoRepair", "name": "Joe's Auto Repair"}))
        for f in (title, alt, schema):
            self.assertTrue(after_approval(f))
            f.refresh_from_db()
            self.assertEqual(f.status, "verified", f"{f.kind}: {f.error}")
        connector.rollback_fix(title, "test")
        title.refresh_from_db()
        self.assertEqual(title.status, "reverted")
        self.assertEqual(self.wp.fields["title"]["/brakes/"], "")

    def test_never_overwrites_a_human_edit(self):
        from core.views_fixes import after_approval
        f = self.fix("title", new_value="Brake Repair in Kinston, NC | Joe's Auto Repair")
        self.wp.fields["title"]["/brakes/"] = "Typed by the client"
        after_approval(f)
        f.refresh_from_db()
        self.assertEqual(f.status, "failed")
        self.assertEqual(self.wp.fields["title"]["/brakes/"], "Typed by the client")

    def test_link_outside_content_fails_clearly(self):
        from core.views_fixes import after_approval
        f = self.fix("broken_link", path="/", target=f"{BASE}/missing/", new_value=f"{BASE}/brakes/")
        after_approval(f)
        f.refresh_from_db()
        self.assertEqual(f.status, "failed")
        self.assertIn("editable content", f.error)

    def test_redirecting_site_url_is_an_error_not_success(self):
        connector.TRANSPORT = httpx.MockTransport(lambda r: httpx.Response(301, headers={"location": "https://www.joesauto.test/"}))
        self.assertFalse(connector.test_connection(self.site))
        self.assertIn("redirects", self.site.connector.last_error)

    def test_fixes_approved_before_connecting_are_sent_later(self):
        f = self.fix("title", new_value="Brake Repair in Kinston, NC | Joe's Auto Repair")
        self.assertEqual(connector.send_waiting(self.site), 1)
        f.refresh_from_db()
        self.assertEqual(f.status, "verified")

    def test_noindex_chosen_by_you_applies_verifies_and_rolls_back(self):
        User.objects.create_user("jared", password="pw-12345-long")
        self.client.login(username="jared", password="pw-12345-long")
        page = self.site.pages.get(url=f"{BASE}/brakes/")
        self.client.post(f"/pages/{page.id}/noindex/", {"reason": "Old promo"})
        f = Fix.objects.get(kind="noindex")
        self.assertEqual((f.status, f.decided_by, f.rationale), ("verified", "you", "Old promo"), f.error)
        self.assertIn("/brakes/", self.wp.noindex)
        connector.rollback_fix(f)
        self.assertNotIn("/brakes/", self.wp.noindex)
        home = self.site.pages.get(url=f"{BASE}/")
        self.client.post(f"/pages/{home.id}/noindex/")
        self.assertEqual(Fix.objects.get(kind="noindex", page=home).status, "rejected")
        self.assertNotIn("/", self.wp.noindex)

    def test_builder_edits_need_both_switches_and_trust(self):
        conn = self.site.connector
        conn.allow_builder, conn.builder_allowed_wp = True, True
        conn.save()
        self.assertFalse(connector.builder_enabled(self.site))
        page = self.site.pages.first()
        for i in range(10):
            Fix.objects.create(site=self.site, page=page, kind="image_alt", target=str(i), new_value="x", status="verified", decided_by="you")
        self.assertTrue(connector.builder_enabled(self.site))
        conn.builder_allowed_wp = False
        conn.save()
        self.assertFalse(connector.builder_enabled(self.site))


# ------------------------------------------------------------------ crawling through the plugin

class PluginWordPress(FakeWordPress):
    """Connector 1.2+: also loads the site's own pages for the hub, without following redirects."""
    def __init__(self, version="1.2.0"):
        super().__init__()
        self.version, self.fetched = version, []

    def handler(self, req):
        u = str(req.url)
        if "query-rocket/v1/fetch" in u:
            body = json.loads(req.content)
            if not body["url"].startswith(BASE):
                return httpx.Response(400, json={"message": "Query Rocket can only fetch pages on this site."})
            self.fetched.append(body["url"])
            inner = httpx.Request("GET", body["url"])
            r = site_handler(inner) if "qr_verify" not in body["url"] else self.render(inner.url.path)
            return httpx.Response(200, json={
                "status": r.status_code, "content_type": r.headers.get("content-type", ""),
                "location": r.headers.get("location", ""), "ms": 42, "via": "loopback",
                "body_b64": base64.b64encode(r.content).decode()})
        r = super().handler(req)
        if "query-rocket/v1/status" in u:
            return httpx.Response(200, json={"seo_plugin": "rankmath", "plugin_version": self.version, "wp_version": "6.8", "can_fetch": True})
        return r


def blocked(req):
    return httpx.Response(403, text="Blocked by firewall", headers={"content-type": "text/html"})


class PluginCrawlTests(Base):
    def setUp(self):
        super().setUp()
        self.wp = PluginWordPress()
        connector.TRANSPORT = httpx.MockTransport(self.wp.handler)
        SiteConnector.objects.create(site=self.site, secret_enc=encrypt(SECRET))
        self.site.refresh_from_db()
        crawler.TRANSPORT = httpx.MockTransport(blocked)  # the hub's own crawler is blocked by the site

    def test_blocked_site_crawls_through_the_plugin(self):
        run = self.crawl()
        self.assertEqual(run.status, "done", run.error)
        self.assertEqual(run.via, "plugin")
        self.assertIn(f"{BASE}/robots.txt", self.wp.fetched)
        self.assertIn(f"{BASE}/sitemap.xml", self.wp.fetched)
        page = self.site.pages.get(url=f"{BASE}/brakes/")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.response_ms, 42)  # the site's own timing, not the hub round trip
        self.assertEqual(self.site.pages.get(url=f"{BASE}/missing/").status_code, 404)
        self.assertTrue(self.site.issues.filter(code="links_broken").exists())

    def test_redirects_are_followed_hop_by_hop(self):
        from core.plugin_fetch import PluginTransport
        c = crawler.Crawler(BASE, delay=0, transport=PluginTransport(self.site))
        r = c._fetch_http(f"{BASE}/old-brakes/")
        c.close()
        self.assertEqual(r.status, 301)
        self.assertEqual(r.redirect_to, f"{BASE}/brakes/")
        self.assertIn("Brake repair", r.html)

    def test_redirect_to_another_website_is_followed_directly(self):
        from core.plugin_fetch import PluginTransport
        c = crawler.Crawler(BASE, delay=0, transport=PluginTransport(self.site))
        r = c._fetch_http(f"{BASE}/away/")
        c.close()
        self.assertEqual((r.status, r.redirect_to), (301, "https://partner.test/page/"))
        self.assertNotIn("https://partner.test/page/", self.wp.fetched)

    def test_older_plugin_falls_back_to_direct(self):
        self.wp.version = "1.1.0"
        crawler.TRANSPORT = httpx.MockTransport(site_handler)
        run = self.crawl()
        self.assertEqual(run.status, "done", run.error)
        self.assertEqual(run.via, "direct")
        self.assertEqual(self.wp.fetched, [])

    def test_direct_setting_never_uses_the_plugin(self):
        self.site.crawl_via = Site.CRAWL_DIRECT
        self.site.save()
        run = self.crawl()
        self.assertEqual(run.status, "failed")
        self.assertIn("connect the WordPress plugin", run.error)
        self.assertEqual(self.wp.fetched, [])

    def test_plugin_setting_with_old_plugin_fails_clearly_and_keeps_data(self):
        self.crawl()
        before = self.site.pages.count()
        self.wp.version = "1.1.0"
        self.site.crawl_via = Site.CRAWL_PLUGIN
        self.site.save()
        run = self.crawl()
        self.assertEqual(run.status, "failed")
        self.assertIn("needs 1.2.0 or newer", run.error)
        self.assertEqual(self.site.pages.count(), before)

    def test_fixes_verify_through_the_plugin(self):
        from core.views_fixes import after_approval
        self.crawl()
        connector.sync_wp_pages(self.site)
        page = self.site.pages.get(url=f"{BASE}/brakes/")
        f = Fix.objects.create(site=self.site, page=page, kind="title", new_value="Brake Repair in Kinston, NC | Joe's Auto Repair",
                               validation=[{"check": "x", "ok": True, "hard": True}], status="approved", decided_by="you")
        self.assertTrue(after_approval(f))
        f.refresh_from_db()
        self.assertEqual(f.status, "verified", f.error)
        self.assertTrue(any("qr_verify" in u for u in self.wp.fetched))

    def test_crawl_setting_screen(self):
        User.objects.create_user("chet", password="pw-12345-long")
        self.client.login(username="chet", password="pw-12345-long")
        self.client.post(f"/sites/{self.site.id}/wordpress/", {"crawl": "1", "crawl_via": "direct"})
        self.site.refresh_from_db()
        self.assertEqual(self.site.crawl_via, "auto", "someone without settings rights changed the site's connection")
        User.objects.create_user("jared", password="pw-12345-long", is_staff=True)
        self.client.login(username="jared", password="pw-12345-long")
        r = self.client.get(f"/sites/{self.site.id}/wordpress/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "How crawls run")
        self.client.post(f"/sites/{self.site.id}/wordpress/", {"crawl": "1", "crawl_via": "direct"})
        self.site.refresh_from_db()
        self.assertEqual(self.site.crawl_via, "direct")


# ------------------------------------------------------------------ round two

class RoundTwoTests(Base):
    def test_outbound_link_replacement_is_allowed(self):
        ctx = {"url": f"{BASE}/about/", "live_urls": [f"{BASE}/brakes/"]}
        self.assertFalse(failures(validate("broken_link", "https://www.linkedin.com/in/joe-smith", ctx)))
        self.assertFalse(failures(validate("broken_link", f"{BASE}/brakes/", ctx)))
        self.assertTrue(failures(validate("broken_link", "not a url", ctx)))
        self.assertTrue(failures(validate("broken_link", f"{BASE}/missing/", ctx)))  # own site: must be a live page

    def test_ai_errors_show_on_the_fixes_page(self):
        from core import fixer
        class BadRequestError(Exception):
            pass
        self.crawl()
        boom = BadRequestError("Your credit balance is too low to access the Anthropic API.")
        with override_settings(ANTHROPIC_API_KEY="test"), mock.patch.object(ai_fix, "_call_tool", side_effect=boom):
            fixer.generate_fixes(self.site)
        self.site.refresh_from_db()
        self.assertIn("credit balance is too low", self.site.ai_error)
        User.objects.create_user("jared", password="pw-12345-long")
        self.client.login(username="jared", password="pw-12345-long")
        self.assertContains(self.client.get(f"/sites/{self.site.id}/fixes/"), "Add credits")

    def test_fixes_are_written_after_every_crawl_without_autopilot(self):
        self.crawl(write_fixes=True)
        self.assertTrue(self.site.fixes.exists())
        self.assertIsNotNone(self.site.fixes_run_at)

    def _login(self):
        User.objects.create_user("jared", password="pw-12345-long")
        self.client.login(username="jared", password="pw-12345-long")

    def _fix(self, **kw):
        page = self.site.pages.get(url=f"{BASE}/brakes/")
        base = dict(site=self.site, page=page, kind="title", new_value="Brake Repair in Kinston NC | Joe's Auto Repair",
                    validation=[{"check": "x", "ok": True, "hard": True}], reviewer_verdict="approve")
        return Fix.objects.create(**{**base, **kw})

    def test_edited_fix_goes_back_through_review(self):
        self.crawl()
        self._login()
        f = self._fix()
        with override_settings(ANTHROPIC_API_KEY="test"), mock.patch.object(ai_fix, "_call_tool",
                return_value={"decision": "reject", "reason": "Says 24/7 but the page doesn't."}) as m:
            self.client.post(f"/fix/{f.id}/", {"action": "edit", "value": "Brake Repair in Kinston NC, Open Late | Joe's Auto"})
        f.refresh_from_db()
        self.assertTrue(m.called)
        self.assertIn("edited this value by hand", m.call_args.args[2])
        self.assertEqual((f.status, f.reviewer_verdict), ("proposed", "reject"))
        self.assertIn("Reviewed your edit", f.reviewer_notes)
        self.client.post(f"/fix/{f.id}/", {"action": "approve"})
        f.refresh_from_db()
        self.assertEqual(f.status, "proposed", "a normal approve went through despite the reviewer")

    def test_override_approves_but_never_counts_toward_autopilot(self):
        from core.outcomes import trust
        self.crawl()
        self._login()
        f = self._fix(status="rejected", reviewer_verdict="reject",
                      validation=[{"check": "Every number appears on the page", "ok": False, "hard": True}])
        self.client.post(f"/fix/{f.id}/", {"action": "override"})
        f.refresh_from_db()
        self.assertEqual((f.status, f.decided_by), ("approved", "override"))
        self.assertEqual(trust("title")["approved"], 0)
        empty = self._fix(new_value=" ", status="rejected", reviewer_verdict="reject")
        self.client.post(f"/fix/{empty.id}/", {"action": "override"})
        empty.refresh_from_db()
        self.assertEqual(empty.status, "rejected", "an empty value was overridden onto the site")

    def test_autopilot_screen_says_why_a_type_is_locked(self):
        self.crawl()
        self._login()
        for i in range(10):
            self._fix(kind="image_alt", target=str(i), status="verified" if i < 8 else "rejected", decided_by="you", reviewer_verdict="")
        r = self.client.get(f"/sites/{self.site.id}/autopilot/")
        self.assertContains(r, "approve 2 more image alt text fixes")
        self.assertContains(r, "Your score is also 80%")
        self.assertNotContains(r, "Noindex page")

    def test_model_defaults(self):
        from django.conf import settings
        self.assertEqual(settings.AI_MODEL_PROFILE, "claude-sonnet-5-5")


# ------------------------------------------------------------------ settings, setup, account

class SettingsTests(Base):
    def setUp(self):
        super().setUp()
        from core import conf
        conf.clear()
        self.owner = User.objects.create_superuser("jared", "jared@gearboost.test", "pw-12345-long")
        self.client.login(username="jared", password="pw-12345-long")

    def post(self, section, **data):
        url = "/ops/setup/" if section in ("ai", "google", "email", "maps", "engines") else "/settings/"
        return self.client.post(url, {"section": section, **data})

    def test_settings_saved_in_the_app_override_env(self):
        from core import conf
        from core.models import AppSettings
        with override_settings(ANTHROPIC_API_KEY="", AI_MODEL_PROFILE="claude-sonnet-5-5"):
            self.assertFalse(ai.ai_enabled())
            self.post("ai", anthropic_key="sk-ant-test-123", ai_model_profile="claude-opus-5-5", ai_model_classify="")
            self.assertTrue(ai.ai_enabled())
            self.assertEqual(conf.get("AI_MODEL_PROFILE"), "claude-opus-5-5")
            self.assertEqual(conf.get("AI_MODEL_CLASSIFY"), settings_mod.AI_MODEL_CLASSIFY, "blank should fall back to .env")
        raw = AppSettings.load().anthropic_key_enc
        self.assertNotIn("sk-ant-test-123", raw, "API key stored in plain text")
        self.assertNotContains(self.client.get("/ops/setup/"), "sk-ant-test-123")
        # Saving again with the key field blank keeps it
        self.post("ai", anthropic_key="", ai_model_profile="", ai_model_classify="")
        self.assertEqual(conf.get("ANTHROPIC_API_KEY"), "sk-ant-test-123")

    def test_email_api_provider_sends_over_https(self):
        from anymail.backends.mailgun import EmailBackend as MailgunBackend
        from anymail.backends.postmark import EmailBackend as PostmarkBackend
        from core import conf
        from core.models import AppSettings
        with override_settings(EMAIL_HOST="", EMAIL_PROVIDER="", EMAIL_API_KEY=""):
            self.assertFalse(conf.email_configured())
            self.post("email", report_email_to="a@x.com", email_from="QR <qr@x.com>", email_provider="postmark",
                      email_api_key="pm-token-123", smtp_host="", smtp_port="", smtp_user="", smtp_password="")
            self.assertTrue(conf.email_configured())
            self.assertEqual(conf.email_provider(), "postmark")
            conn = conf.mail_connection()
            self.assertIsInstance(conn, PostmarkBackend)
            self.assertEqual(conn.server_token, "pm-token-123")
            self.assertNotIn("pm-token-123", AppSettings.load().email_api_key_enc, "API key stored in plain text")
            self.assertNotContains(self.client.get("/ops/setup/"), "pm-token-123")
            self.assertContains(self.client.get("/ops/setup/"), "Sending through Postmark API")
            # Blank key on re-save keeps the saved one; EU Mailgun gets the EU endpoint
            self.post("email", report_email_to="a@x.com", email_from="QR <qr@x.com>", email_provider="mailgun_eu",
                      email_api_key="", smtp_host="", smtp_port="", smtp_user="", smtp_password="")
            conn = conf.mail_connection()
            self.assertIsInstance(conn, MailgunBackend)
            self.assertEqual(conn.api_key, "pm-token-123")
            self.assertIn("api.eu.mailgun.net", conn.api_url)
            # Choosing SMTP turns the API off
            self.post("email", report_email_to="a@x.com", email_from="QR <qr@x.com>", email_provider="smtp",
                      email_api_key="", smtp_host="", smtp_port="", smtp_user="", smtp_password="")
            self.assertEqual(conf.email_provider(), "")
            self.assertFalse(conf.email_configured())

    def test_email_through_connected_google_account(self):
        import base64
        from django.core import mail as djmail
        from core import conf
        from core.mail_google import GmailBackend
        sent = []

        def handler(req):
            u = str(req.url)
            if "oauth2.googleapis.com/token" in u:
                return httpx.Response(200, json={"access_token": "at", "expires_in": 3600})
            if "gmail.googleapis.com" in u:
                sent.append(base64.urlsafe_b64decode(json.loads(req.content)["raw"]).decode())
                return httpx.Response(200, json={"id": "m1"})
            return httpx.Response(404)

        google.TRANSPORT = httpx.MockTransport(handler)
        with override_settings(EMAIL_HOST="", EMAIL_PROVIDER="", EMAIL_API_KEY="", GOOGLE_CLIENT_ID="cid",
                               GOOGLE_CLIENT_SECRET="sec"):
            # The "Allow sending" link asks Google for gmail.send; a plain connect doesn't
            r = self.client.get("/google/connect/?send=1")
            self.assertIn("gmail.send", r["Location"])
            self.assertNotIn("gmail.send", google.auth_url("s"))
            google.save_account("ops@x.com", "rt", "at", 3600, scopes="openid email")
            self.post("email", report_email_to="a@x.com", email_from="QR <jared@x.com>", email_provider="google",
                      email_api_key="", smtp_host="", smtp_port="", smtp_user="", smtp_password="")
            self.assertFalse(conf.email_configured(), "no account allowed to send yet")
            google.save_account("ops@x.com", "rt", "at", 3600, scopes=f"openid email {google.GMAIL_SEND_SCOPE}")
            google.save_account("jared@x.com", "rt2", "at2", 3600, scopes=f"email {google.GMAIL_SEND_SCOPE}")
            self.assertTrue(conf.email_configured())
            self.assertIsInstance(conf.mail_connection(), GmailBackend)
            self.assertContains(self.client.get("/ops/setup/"), "Sending from Gmail")
            n = djmail.send_mail("Hi", "Report body", conf.get("DEFAULT_FROM_EMAIL"), ["a@x.com"],
                                 connection=conf.mail_connection())
            self.assertEqual(n, 1)
            self.assertIn("Subject: Hi", sent[0])
            self.assertIn("jared@x.com", sent[0])
            from core.mail_google import sending_account
            self.assertEqual(sending_account("QR <jared@x.com>").email, "jared@x.com", "should match the From address")
            self.assertEqual(sending_account("nobody@x.com").email, "ops@x.com")

    def test_email_api_provider_from_env(self):
        from anymail.backends.resend import EmailBackend as ResendBackend
        from core import conf
        with override_settings(EMAIL_HOST="", EMAIL_PROVIDER="resend", EMAIL_API_KEY="re_123"):
            conf.clear()
            self.assertTrue(conf.email_configured())
            self.assertIsInstance(conf.mail_connection(), ResendBackend)

    def test_crawl_email_and_autopilot_settings(self):
        from core import conf
        self.post("crawl", crawl_interval_days="3", crawl_delay_seconds="1.5", default_max_pages="200", fix_max_per_run="10")
        self.assertEqual((conf.get("CRAWL_INTERVAL_DAYS"), conf.get("FIX_MAX_PER_RUN")), (3, 10))
        self.assertContains(self.client.get("/seo/"), 'value="200"')  # new-site form uses the new default
        r = self.post("email", report_email_to="a@x.com, nope", email_from="", smtp_host="", smtp_port="", smtp_user="", smtp_password="")
        self.assertContains(r, "isn&#x27;t an email address")
        self.post("email", report_email_to="a@x.com, b@x.com", email_from="QR <qr@x.com>", smtp_host="", smtp_port="",
                  smtp_user="", smtp_password="")
        self.assertEqual(conf.get("REPORT_EMAIL_TO"), ["a@x.com", "b@x.com"])
        self.client.post("/settings/", {"section": "autopilot", "paused": "1"})
        self.assertTrue(conf.get("AUTOPILOT_PAUSED"))

    def test_test_email_uses_saved_settings(self):
        from django.core import mail
        self.client.post("/settings/test/email/")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["jared@gearboost.test"])

    def test_test_ai_explains_problems(self):
        class AuthenticationError(Exception):
            pass
        with override_settings(ANTHROPIC_API_KEY="bad"), mock.patch.object(ai, "_client") as c:
            c.return_value.messages.create.side_effect = AuthenticationError("invalid x-api-key")
            r = self.client.post("/settings/test/ai/", follow=True)
        self.assertContains(r, "Anthropic refused the API key")

    def test_team_members_can_view_but_not_change_site_connections(self):
        from core.models import Autopilot
        User.objects.create_user("chet", "chet@x.com", "pw-12345-long")
        self.client.logout()
        self.client.login(username="chet", password="pw-12345-long")
        self.assertEqual(self.client.get(f"/sites/{self.site.id}/autopilot/").status_code, 200)
        r = self.client.post(f"/sites/{self.site.id}/autopilot/", {"enabled": "on", "kinds": ["title"]}, follow=True)
        self.assertContains(r, "Only people who can change settings")
        self.assertFalse(Autopilot.objects.filter(site=self.site, enabled=True).exists())
        self.client.post(f"/sites/{self.site.id}/delete/", {"confirm_name": self.site.name})
        self.assertTrue(Site.objects.filter(id=self.site.id).exists())
        self.assertEqual(self.client.get("/google/connect/").status_code, 302)
        self.assertNotIn("accounts.google.com", self.client.get("/google/connect/")["Location"])

    def test_only_staff_can_change_settings_or_add_people(self):
        User.objects.create_user("chet", "chet@x.com", "pw-12345-long")
        self.client.logout()
        self.client.login(username="chet", password="pw-12345-long")
        self.assertEqual(self.client.get("/settings/").status_code, 302)
        self.client.post("/settings/users/add/", {"username": "sneaky", "password": "pw-12345-long"})
        self.assertFalse(User.objects.filter(username="sneaky").exists())
        self.assertEqual(self.client.get("/account/").status_code, 200)

    def test_team(self):
        self.client.post("/settings/users/add/", {"username": "audrey", "email": "a@x.com", "password": "pw-12345-long"})
        u = User.objects.get(username="audrey")
        self.assertFalse(u.is_staff)
        self.client.post(f"/settings/users/{u.id}/remove/")
        u.refresh_from_db()
        self.assertFalse(u.is_active)
        self.client.post(f"/settings/users/{self.owner.id}/remove/")
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.is_active, "removed yourself")

    def test_account_profile_password_and_report(self):
        from core import conf
        self.client.post("/account/", {"form": "profile", "first_name": "Jared", "last_name": "C", "email": "jared@gearboost.test",
                                       "weekly_report": "on"})
        self.assertIn("jared@gearboost.test", conf.get("REPORT_EMAIL_TO"))
        self.client.post("/account/", {"form": "password", "old_password": "pw-12345-long",
                                       "new_password1": "Rocket-launch-2026!", "new_password2": "Rocket-launch-2026!"})
        self.assertEqual(self.client.get("/account/").status_code, 200, "logged out after changing password")
        self.client.logout()
        self.assertTrue(self.client.login(username="jared", password="Rocket-launch-2026!"))
        self.client.post("/account/", {"form": "profile", "first_name": "Jared", "last_name": "C", "email": "jared@gearboost.test"})
        self.assertNotIn("jared@gearboost.test", conf.get("REPORT_EMAIL_TO"))

    def test_setup_checklist_and_dashboard_nudge(self):
        self.assertRedirects(self.client.get("/setup/"), "/ops/setup/", fetch_redirect_response=False)
        r = self.client.get("/ops/setup/")
        self.assertContains(r, "Background worker running")
        self.assertContains(r, "First client site added")
        self.assertContains(self.client.get("/seo/"), "Finish setting up Query Rocket")
        self.client.post("/ops/setup/", {"section": "hide", "hide": "1"})
        self.assertNotContains(self.client.get("/seo/"), "Finish setting up Query Rocket")

    def test_master_setup_is_owners_only(self):
        from core import conf
        User.objects.create_user("tristan", "t@x.com", "pw-12345-long", is_staff=True)
        self.client.login(username="tristan", password="pw-12345-long")
        self.assertEqual(self.client.get("/settings/").status_code, 200)  # day-to-day settings still open to staff
        self.assertNotContains(self.client.get("/settings/"), "Anthropic API key")
        self.assertNotEqual(self.client.get("/ops/setup/").status_code, 200)
        self.client.post("/ops/setup/", {"section": "ai", "anthropic_key": "sk-ant-sneaky", "ai_model_profile": ""})
        self.client.post("/settings/", {"section": "ai", "anthropic_key": "sk-ant-sneaky", "ai_model_profile": ""})
        self.client.post("/settings/test/email/")
        self.assertNotEqual(conf.get("ANTHROPIC_API_KEY"), "sk-ant-sneaky")
        self.assertNotContains(self.client.get("/seo/"), "Finish setting up Query Rocket")

    def test_model_dropdowns(self):
        from core import conf
        r = self.client.get("/ops/setup/")
        self.assertContains(r, '<select name="ai_model_profile"')
        self.assertContains(r, "Sonnet 5.5 · better writing, mid cost · recommended")
        self.assertContains(r, f"Default ({'Sonnet 5.5' if settings_mod.AI_MODEL_PROFILE == 'claude-sonnet-5-5' else settings_mod.AI_MODEL_PROFILE})")
        self.post("ai", anthropic_key="", ai_model_profile="__other", ai_model_profile__other=" claude-custom-1 ",
                  ai_model_classify="claude-haiku-5-5")
        self.assertEqual((conf.get("AI_MODEL_PROFILE"), conf.get("AI_MODEL_CLASSIFY")), ("claude-custom-1", "claude-haiku-5-5"))
        r = self.client.get("/ops/setup/")
        self.assertContains(r, 'value="__other" selected')
        self.assertContains(r, 'value="claude-custom-1"')

    def test_fix_records_who_approved(self):
        self.crawl()
        page = self.site.pages.get(url=f"{BASE}/brakes/")
        f = Fix.objects.create(site=self.site, page=page, kind="title", new_value="Brake Repair in Kinston NC | Joe's Auto Repair",
                               validation=[{"check": "x", "ok": True, "hard": True}], reviewer_verdict="approve")
        self.client.post(f"/fix/{f.id}/", {"action": "approve"})
        f.refresh_from_db()
        self.assertEqual(f.decided_user, self.owner)


# ------------------------------------------------------------------ learning

class LearningTests(Base):
    def setUp(self):
        super().setUp()
        self.crawl()
        self.owner = User.objects.create_superuser("jared", "j@x.com", "pw-12345-long")
        self.client.login(username="jared", password="pw-12345-long")
        self.page = self.site.pages.get(url=f"{BASE}/brakes/")

    def make(self, **kw):
        base = dict(site=self.site, page=self.page, kind="title", new_value="Brake Repair in Kinston NC | Joe's Auto Repair",
                    validation=[{"check": "x", "ok": True, "hard": True}], reviewer_verdict="approve")
        return Fix.objects.create(**{**base, **kw})

    def test_edits_and_reject_reasons_are_kept(self):
        f = self.make()
        with override_settings(ANTHROPIC_API_KEY=""):
            self.client.post(f"/fix/{f.id}/", {"action": "edit", "value": "Kinston Brake Repair | Joe's Auto Repair Shop"})
        f.refresh_from_db()
        self.assertEqual(f.original_value, "Brake Repair in Kinston NC | Joe's Auto Repair")
        g = self.make(target="x")
        self.client.post(f"/fix/{g.id}/", {"action": "reject", "reason": "Too salesy"})
        g.refresh_from_db()
        self.assertEqual((g.status, g.reject_reason, g.decided_user), ("rejected", "Too salesy", self.owner))

    def _edits(self, n=5):
        now = timezone.now()
        return [self.make(target=str(i), original_value="Brake Repair Services | Joe's Auto", human_edited=True,
                          status="approved", decided_by="you", decided_at=now, decided_user=self.owner).id for i in range(n)]

    def test_lessons_are_suggested_from_your_edits_and_not_duplicated(self):
        from core import learning
        from core.models import Lesson
        ids = self._edits()
        reply = {"lessons": [
            {"text": "Put the town in the title.", "why": "You added Kinston every time.", "source": "edits", "fix_ids": ids[:3], "site_only": None},
            {"text": "Made-up lesson", "why": "x", "source": "edits", "fix_ids": [999999], "site_only": None},
        ]}
        with override_settings(ANTHROPIC_API_KEY="test"), mock.patch.object(ai, "_call_tool", return_value=reply) as m:
            learning.find_lessons()
            learning.find_lessons()
        self.assertIn("Brake Repair Services | Joe's Auto", m.call_args_list[0].args[2])
        lessons = Lesson.objects.all()
        self.assertEqual([l.text for l in lessons], ["Put the town in the title."], "bad evidence or a duplicate got through")
        self.assertEqual(lessons[0].status, "suggested")

    def test_results_become_lessons(self):
        from core import learning
        from core.models import Lesson
        self.site.profile = {**PROFILE}
        self.site.save()
        applied = timezone.now() - timedelta(days=40)
        for i in range(9):
            self.make(target=f"a{i}", new_value="Brake Repair in Kinston NC | Joe's Auto", status="verified", applied_at=applied, outcome_status="improved")
            self.make(target=f"b{i}", new_value="Brake Repair and Rotors | Joe's Auto", status="verified", applied_at=applied, outcome_status="neutral")
        with override_settings(ANTHROPIC_API_KEY=""):
            learning.find_lessons()
        l = Lesson.objects.get(source="results", kind="title", text__icontains="names the town")
        self.assertIn("100% of the time", l.why)

    def test_only_approved_lessons_reach_the_ai_and_fixes_record_them(self):
        from core import fixer
        from core.models import Lesson
        on = Lesson.objects.create(kind="title", text="Lead with the town name.", source="edits", status="active", decided_at=timezone.now())
        Lesson.objects.create(kind="title", text="Waiting lesson.", source="edits")
        prompts = []
        def spy(model, system, prompt, tool, max_tokens=0):
            prompts.append(prompt if isinstance(prompt, str) else " ".join(b.get("text", "") for b in prompt if b.get("type") == "text"))
            return fake_ai(model, system, prompt, tool, max_tokens)
        self.site.profile_confirmed = True
        self.site.save()
        with override_settings(ANTHROPIC_API_KEY="test"), mock.patch.object(ai_fix, "_call_tool", spy):
            fixer.generate_fixes(self.site)
        title_prompts = [p for p in prompts if "new HTML <title>" in p or "Change type: title" in p]
        self.assertTrue(title_prompts and all("Lead with the town name." in p for p in title_prompts))
        self.assertFalse(any("Waiting lesson." in p for p in prompts))
        self.assertTrue(all(on.id in f.lessons_used for f in Fix.objects.filter(kind="title")))
        self.assertFalse(any(Fix.objects.filter(kind="schema_local_business").values_list("lessons_used", flat=True)))

    def test_learning_page_actions_and_reports(self):
        from core.models import Lesson
        self._edits(3)
        l = Lesson.objects.create(kind="title", text="Put the town in the title.", source="edits", evidence={"support": 3})
        for i in range(3):
            self.make(target=f"r{i}", status="rejected", decided_by="you", decided_at=timezone.now(), reject_reason="Too salesy" + "." * (i % 2))
        r = self.client.get("/learning/")
        self.assertContains(r, 'Too salesy <span class="count-pill">3</span>')
        self.assertContains(r, "Put the town in the title.")
        self.assertContains(r, "Month by month")
        self.client.post(f"/learning/{l.id}/", {"action": "approve", "text": "Put the town first in the title."})
        l.refresh_from_db()
        self.assertEqual((l.status, l.text, l.edited, l.decided_user), ("active", "Put the town first in the title.", True, self.owner))
        self.client.post(f"/learning/{l.id}/", {"action": "turn_off"})
        l.refresh_from_db()
        self.assertEqual(l.status, "dismissed")

    def test_learning_is_owner_only(self):
        User.objects.create_user("partner", "p@x.com", "pw-12345-long", is_staff=True)
        self.client.logout()
        self.client.login(username="partner", password="pw-12345-long")
        self.assertEqual(self.client.get("/learning/").status_code, 302)


# ------------------------------------------------------------------ map pack coverage and AI visibility

JOES, RIVAL = "ChIJjoes", "ChIJrival"


def places_handler(req):
    u = str(req.url)
    if req.headers.get("x-goog-api-key") != "maps-key":
        return httpx.Response(403, json={"error": {"message": "API key not valid"}})
    if u.endswith("places:searchText"):
        body = json.loads(req.content)
        if "locationBias" not in body:  # finding the business
            assert "places.id" in req.headers["x-goog-fieldmask"]
            return httpx.Response(200, json={"places": [
                {"id": RIVAL, "displayName": {"text": "Joe's Garage"}, "formattedAddress": "9 Elm St", "location": {"latitude": 35.3, "longitude": -77.6}, "websiteUri": "https://joesgarage.test"},
                {"id": JOES, "displayName": {"text": "Joe's Auto Repair"}, "formattedAddress": "100 Main St, Kinston NC", "location": {"latitude": 35.26, "longitude": -77.58}, "websiteUri": f"{BASE}/"}]})
        assert req.headers["x-goog-fieldmask"] == "places.id", "grid searches must stay on the free ID-only tier"
        lat = body["locationBias"]["circle"]["center"]["latitude"]
        ids = [JOES, RIVAL, "x1"] if lat >= 35.26 else [RIVAL, "x1", "x2"]   # strong north of the shop, missing south
        return httpx.Response(200, json={"places": [{"id": i} for i in ids]})
    if "/places/" in u:
        if req.headers["x-goog-fieldmask"].startswith("rating"):
            return httpx.Response(200, json={"rating": 4.7, "userRatingCount": 63})
        return httpx.Response(200, json={"displayName": {"text": "Joe's Garage" if RIVAL in u else "Other Shop"}})
    return httpx.Response(404)


class MapPackTests(Base):
    def setUp(self):
        super().setUp()
        from core import localmap
        localmap.TRANSPORT = httpx.MockTransport(places_handler)
        self.addCleanup(setattr, localmap, "TRANSPORT", None)
        self.crawl()
        self.site.profile = dict(PROFILE)
        self.site.profile_confirmed = True
        self.site.save()
        User.objects.create_superuser("jared", "j@x.com", "pw-12345-long")
        self.client.login(username="jared", password="pw-12345-long")

    def test_grid_math(self):
        from core.localmap import grid_points
        pts = grid_points(35.26, -77.58, 3, 1.0)
        self.assertEqual(len(pts), 9)
        self.assertEqual(pts[4], (35.26, -77.58))
        self.assertAlmostEqual(pts[1][0] - pts[4][0], 1 / 69.0, places=5)

    def test_find_business_scan_and_page(self):
        from core.models import MapKeyword, MapScan
        with override_settings(GOOGLE_MAPS_API_KEY="maps-key"):
            r = self.client.get(f"/sites/{self.site.id}/map/?find=1")
            self.assertContains(r, "Auto Repair")
            self.assertLess(r.content.find(b"Joe&#x27;s Auto Repair"), r.content.find(b"Joe&#x27;s Garage"), "the site's own listing should be first")
            self.client.post(f"/sites/{self.site.id}/map/", {"action": "use", "id": JOES, "name": "Joe's Auto Repair",
                                                             "address": "100 Main St", "lat": "35.26", "lng": "-77.58"})
            self.site.refresh_from_db()
            self.assertEqual((self.site.place_id, self.site.place_reviews), (JOES, 63))
            self.client.post(f"/sites/{self.site.id}/map/", {"action": "grid", "size": "5", "spacing": "0.5"})
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(f"/sites/{self.site.id}/map/", {"action": "add", "keyword": "Brake Repair"})
            scan = MapScan.objects.get()
            self.assertEqual((scan.status, len(scan.points), scan.grid_size), ("done", 25, 5), scan.error)
            self.assertEqual(scan.top3_pct, 60)   # 3 of 5 rows are at or north of the shop
            self.assertEqual(scan.competitors[0]["name"], "Joe's Garage")
            self.assertEqual(MapKeyword.objects.get().keyword, "brake repair")
            r = self.client.get(f"/sites/{self.site.id}/map/")
            self.assertContains(r, "in the map pack instead")
            self.assertContains(r, '"rank": 1')

    def test_bad_key_is_explained(self):
        from core import localmap
        with override_settings(GOOGLE_MAPS_API_KEY="wrong"):
            with self.assertRaises(localmap.PlacesError) as e:
                localmap.find_business(self.site)
        self.assertIn("Places API (New)", str(e.exception))

    def test_local_strength(self):
        from core.localmap import local_strength
        self.site.place_id, self.site.place_rating, self.site.place_reviews = JOES, 4.8, 20
        self.site.save()
        out = local_strength(self.site)
        checks = {c["label"]: c for c in out["checks"]}
        self.assertTrue(checks["Google Business listing found"]["ok"])
        self.assertEqual(checks["50+ Google reviews"]["points"], 4)
        self.assertFalse(checks["LocalBusiness schema on the homepage"]["ok"])
        self.assertIn("Brakes", checks["A page for each service"]["detail"] + checks["A page for each service"]["fix"] + "Brakes")
        self.assertTrue(0 < out["score"] < 100)

    def test_monthly_schedule_only_rescans_old_ones(self):
        from datetime import timedelta as td
        from core.models import MapKeyword, MapScan
        from core.tasks_local import schedule_monthly_scans
        self.site.place_id, self.site.place_lat, self.site.place_lng = JOES, 35.26, -77.58
        self.site.save()
        kw = MapKeyword.objects.create(site=self.site, keyword="brake repair")
        with override_settings(GOOGLE_MAPS_API_KEY="maps-key", OPENAI_API_KEY="", PERPLEXITY_API_KEY="", GEMINI_API_KEY="", ANTHROPIC_API_KEY=""):
            with self.captureOnCommitCallbacks(execute=True):
                schedule_monthly_scans.apply()
            self.assertEqual(kw.scans.count(), 1)
            with self.captureOnCommitCallbacks(execute=True):
                schedule_monthly_scans.apply()
            self.assertEqual(kw.scans.count(), 1, "rescanned too soon")
            MapScan.objects.update(created_at=timezone.now() - td(days=31))
            with self.captureOnCommitCallbacks(execute=True):
                schedule_monthly_scans.apply()
            self.assertEqual(kw.scans.count(), 2)


def engines_handler(req):
    u = str(req.url)
    if "api.openai.com" in u:
        assert json.loads(req.content)["tools"] == [{"type": "web_search"}]
        return httpx.Response(200, json={"output": [{"type": "web_search_call"}, {"type": "message", "content": [{"type": "output_text",
            "text": "Top picks: 1. Joe's Garage 2. Joe's Auto Repair (open till 9pm)", "annotations": [{"type": "url_citation", "url": f"{BASE}/brakes/"}]}]}]})
    if "perplexity" in u:
        return httpx.Response(200, json={"choices": [{"message": {"content": "Try Joe's Garage or Speedy Lube."}}],
                                         "citations": ["https://www.yelp.com/biz/joes-garage"]})
    if "generativelanguage" in u:
        assert json.loads(req.content)["tools"] == [{"google_search": {}}]
        return httpx.Response(429, json={"error": {"message": "Quota exceeded"}})
    return httpx.Response(404)


def fake_reader(model, system, prompt, tool, max_tokens=0):
    if tool["name"] == "save_questions":
        return {"questions": ["Best brake shop in Kinston?", "Is Joe's Auto Repair any good?"]}
    text = prompt.split("Answer:", 1)[1]
    if "Joe's Auto Repair" in text:
        return {"businesses": ["Joe's Garage", "Joe's Auto Repair"], "client_mentioned": True, "client_position": 2,
                "sentiment": "positive", "wrong_facts": ["Says open till 9pm; profile says Mon-Fri 8-5"]}
    return {"businesses": ["Joe's Garage", "Speedy Lube"], "client_mentioned": False, "client_position": None, "sentiment": "none", "wrong_facts": []}


class AIVisibilityTests(Base):
    def setUp(self):
        super().setUp()
        from core import aivis
        aivis.TRANSPORT = httpx.MockTransport(engines_handler)
        self.addCleanup(setattr, aivis, "TRANSPORT", None)
        self.site.profile = dict(PROFILE)
        self.site.save()
        User.objects.create_superuser("jared", "j@x.com", "pw-12345-long")
        self.client.login(username="jared", password="pw-12345-long")

    def run_scan(self):
        from core.models import AIScan
        with override_settings(OPENAI_API_KEY="o", PERPLEXITY_API_KEY="p", GEMINI_API_KEY="g", ANTHROPIC_API_KEY="", AI_VISIBILITY_RUNS=2), \
                mock.patch.object(ai, "_call_tool", fake_reader):
            self.client.post(f"/sites/{self.site.id}/ai-visibility/", {"action": "suggest"})
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(f"/sites/{self.site.id}/ai-visibility/", {"action": "scan"})
        return AIScan.objects.get()

    def test_scan_scores_mentions_citations_competitors_and_sources(self):
        scan = self.run_scan()
        self.assertEqual(scan.status, "done", scan.error)
        self.assertEqual(scan.engines, ["chatgpt", "perplexity", "gemini"])
        s = scan.summary
        n = self.site.ai_prompts.count()
        self.assertGreaterEqual(n, 3)                          # written from the profile (no AI key: built from services and towns)
        self.assertEqual(s["answers"], n * 2 * 2)              # questions x 2 engines that worked x 2 runs
        self.assertEqual(s["mention_pct"], 50)                 # ChatGPT yes, Perplexity no
        self.assertEqual(s["cited_pct"], 50)
        self.assertEqual(s["avg_position"], 2.0)
        self.assertEqual(s["competitors"][0][0], "Joe's Garage")
        self.assertEqual(s["sources"][0][0], "yelp.com")
        self.assertIn("open till 9pm", s["wrong_facts"][0])
        self.assertIn("Gemini failed 3 times", scan.error, "a failing engine should stop being asked and be reported")
        self.assertEqual(scan.answers.filter(engine="gemini").count(), 3)

    def test_client_name_matching(self):
        from core.aivis import is_client
        self.assertTrue(is_client("Joe's Auto", "Joe's Auto Repair"))
        self.assertTrue(is_client("JOES AUTO REPAIR LLC", "Joe's Auto Repair"))
        self.assertFalse(is_client("Joe's Garage", "Joe's Auto Repair"))
        self.assertFalse(is_client("Auto", "Joe's Auto Repair"))

    def test_page(self):
        scan = self.run_scan()
        r = self.client.get(f"/sites/{self.site.id}/ai-visibility/")
        self.assertContains(r, "Sources the AI trusted instead")
        self.assertContains(r, "yelp.com")
        from urllib.parse import quote
        q = self.site.ai_prompts.first().text
        r = self.client.get(f"/sites/{self.site.id}/ai-visibility/?scan={scan.id}&q={quote(q)}")
        self.assertContains(r, "Mentioned, #2, site cited")

    def test_no_engines_is_explained(self):
        with override_settings(OPENAI_API_KEY="", PERPLEXITY_API_KEY="", GEMINI_API_KEY="", ANTHROPIC_API_KEY=""):
            r = self.client.post(f"/sites/{self.site.id}/ai-visibility/", {"action": "scan"}, follow=True)
        self.assertContains(r, "Add at least one AI engine key")


# ------------------------------------------------------------------ results explorer

class ResultsExplorerTests(Base):
    def setUp(self):
        super().setUp()
        from core.explore import SEARCH_LAG
        self.crawl()
        User.objects.create_user("jared", password="pw-12345-long")
        self.client.login(username="jared", password="pw-12345-long")
        self.end = date.today() - timedelta(days=SEARCH_LAG)
        brakes, home = f"{BASE}/brakes/", f"{BASE}/"
        for i in range(56):
            d = self.end - timedelta(days=i)
            recent = i < 28
            PageDaily.objects.create(site=self.site, url=brakes, date=d, clicks=3 if recent else 1, impressions=100, position=6 if recent else 9)
            PageDaily.objects.create(site=self.site, url=home, date=d, clicks=5, impressions=50, position=2)
        from core.models import AnalyticsDaily
        AnalyticsDaily.objects.create(site=self.site, path="/brakes/", date=self.end - timedelta(days=2), sessions=12, key_events=3)
        page = self.site.pages.get(url=brakes)
        applied = timezone.now() - timedelta(days=40)
        Fix.objects.create(site=self.site, page=page, kind="title", new_value="Brake Repair in Kinston", status="verified",
                           decided_by="you", applied_at=applied, outcome_status="improved",
                           baseline={"page": {"clicks": 30}, "site": {"clicks": 200}},
                           outcome={"after": {"clicks": 60}, "site_after": {"clicks": 220}})
        Fix.objects.create(site=self.site, page=page, kind="meta_description", target="m", new_value="x", status="verified",
                           decided_by="autopilot", applied_at=applied, outcome_status="worse",
                           baseline={"page": {"clicks": 30}, "site": {"clicks": 200}},
                           outcome={"after": {"clicks": 20}, "site_after": {"clicks": 200}})

    def get(self, **params):
        from urllib.parse import urlencode
        return self.client.get("/results/?" + urlencode(params))

    def test_overview_totals_and_comparison(self):
        from core import explore
        from django.http import QueryDict
        p = explore.parse(QueryDict("range=28"))
        r = explore.overview(p)
        k = {x["key"]: x for x in r["kpis"]}
        self.assertEqual(k["clicks"]["value"], 28 * 3 + 28 * 5)
        self.assertEqual(k["clicks"]["before"], 28 * 1 + 28 * 5)
        self.assertEqual(k["clicks"]["change"], 33.3)   # (224 - 168) / 168
        self.assertTrue(k["position"]["better"], "position going down is an improvement")
        self.assertEqual(k["key_events"]["value"], 3)
        self.assertEqual(len(r["series"]), 28)
        self.assertEqual(r["series"][-1]["date"], self.end)
        page = self.get(range="28")
        self.assertContains(page, "Compare with previous period")
        self.assertContains(page, '"metric": "Clicks"')

    def test_pages_filter_and_sort(self):
        r = self.get(report="pages", q="brakes", sort="clicks", dir="desc")
        self.assertContains(r, "/brakes/")
        self.assertNotContains(r, ">/<")
        self.assertContains(r, "+200")   # clicks vs previous 28 days
        from core import explore
        from django.http import QueryDict
        rows = explore.pages(explore.parse(QueryDict("report=pages&sort=position&dir=asc")))["rows"]
        self.assertEqual(rows[0]["page"], "/")

    def test_fixes_rows_and_grouping(self):
        from core import explore
        from django.http import QueryDict
        rows = explore.fixes(explore.parse(QueryDict("report=fixes&range=90")))["rows"]
        title = next(r for r in rows if r["kind"] == "title")
        self.assertEqual((title["page_change"], title["site_change"], title["net"]), (100.0, 10.0, 90.0))
        grouped = explore.fixes(explore.parse(QueryDict("report=fixes&range=90&group=decided_by")))["rows"]
        g = {r["group"]: r for r in grouped}
        self.assertEqual((g["you"]["improved"], g["autopilot"]["worse"]), (1, 1))
        only = explore.fixes(explore.parse(QueryDict("report=fixes&range=90&outcome=worse")))["rows"]
        self.assertEqual([r["kind"] for r in only], ["meta_description"])
        self.assertContains(self.get(report="fixes", range="90", group="kind"), "Totals by fix type")

    def test_csv_export(self):
        r = self.get(report="fixes", range="90", format="csv")
        self.assertEqual(r["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("attachment; filename=\"query-rocket-fixes-all-sites-", r["Content-Disposition"])
        body = r.content.decode("utf-8")
        self.assertTrue(body.startswith("﻿Date,Site,Page,Fix type"))
        self.assertIn("Brake Repair in Kinston", body)
        r = self.get(report="pages", site=self.site.id, format="csv")
        self.assertIn("joesauto.test", r["Content-Disposition"])

    def test_searches_position_filter(self):
        from core.models import QueryStat
        QueryStat.objects.create(site=self.site, url=f"{BASE}/brakes/", query="brake repair kinston", clicks=2, impressions=300, position=8.2)
        QueryStat.objects.create(site=self.site, url=f"{BASE}/", query="joes auto", clicks=40, impressions=60, position=1.1)
        r = self.get(report="queries", pos_min="5", pos_max="20")
        self.assertContains(r, "brake repair kinston")
        self.assertNotContains(r, "joes auto")

    def test_map_and_ai_reports(self):
        from core.models import AIScan, MapKeyword, MapScan
        kw = MapKeyword.objects.create(site=self.site, keyword="brake repair")
        for pct in (20, 35):
            MapScan.objects.create(keyword=kw, status="done", center_lat=1, center_lng=1, grid_size=7, spacing_miles=1,
                                   top3_pct=pct, avg_rank=6, found_pct=90, competitors=[{"name": "Speedy"}])
        AIScan.objects.create(site=self.site, status="done", summary={"answers": 8, "mention_pct": 50, "cited_pct": 25,
                              "engines": [{"engine": "chatgpt", "label": "ChatGPT", "answers": 4, "mention_pct": 75, "cited_pct": 50}],
                              "competitors": [["Speedy", 3]]})
        self.assertContains(self.get(report="map"), "+15")
        r = self.get(report="ai", engine="chatgpt")
        self.assertContains(r, "ChatGPT")
        self.assertNotContains(r, "All engines</td>")

    def test_custom_dates_and_login(self):
        r = self.get(range="custom", start="2026-05-01", end="2026-04-01")
        self.assertContains(r, "Pick a start and end date")
        r = self.get(range="custom", start=(self.end - timedelta(days=9)).isoformat(), end=self.end.isoformat())
        self.assertEqual(r.status_code, 200)
        self.client.logout()
        self.assertEqual(self.get().status_code, 302)


# ------------------------------------------------------------------ results and autopilot

class OutcomeTests(Base):
    def setUp(self):
        super().setUp()
        self.crawl()
        self.page = self.site.pages.get(url=f"{BASE}/brakes/")
        self.applied = timezone.now() - timedelta(days=40)
        for d in range(80):
            day = date.today() - timedelta(days=d)
            before = day < self.applied.date()
            PageDaily.objects.create(site=self.site, url=self.page.url, date=day, clicks=5 if before else 1, impressions=100, position=6)
            PageDaily.objects.create(site=self.site, url=f"{BASE}/", date=day, clicks=5, impressions=100, position=3)
        Autopilot.objects.create(site=self.site, enabled=True, kinds=["title"], auto_revert=True)

    def make(self, kind, by="autopilot"):
        from core.outcomes import snapshot_baseline
        f = Fix.objects.create(site=self.site, page=self.page, kind=kind, new_value="x", status="verified", decided_by=by,
                               applied_at=self.applied, change_id="1")
        snapshot_baseline(f)
        return f

    def test_bad_autopilot_title_is_rolled_back(self):
        from core.outcomes import evaluate
        f = self.make("title")
        with mock.patch("core.connector.call") as call:
            self.assertEqual(evaluate(f), "worse")
            call.assert_called_once()
        f.refresh_from_db()
        self.assertEqual(f.status, "reverted")

    def test_human_approved_and_non_ctr_fixes_are_flagged_not_reverted(self):
        from core.outcomes import evaluate
        for f in (self.make("title", by="you"), self.make("image_alt")):
            with mock.patch("core.connector.call") as call:
                self.assertEqual(evaluate(f), "worse")
                call.assert_not_called()

    def test_trust_gate(self):
        from core.outcomes import autopilot_can_apply, trust
        ap = self.site.autopilot
        ap.kinds = ["image_alt"]
        f = Fix.objects.create(site=self.site, page=self.page, kind="image_alt", target="t", new_value="Shop bay",
                               validation=[{"check": "x", "ok": True, "hard": True}], reviewer_verdict="approve", confidence=0.9, risk="auto")
        self.assertFalse(autopilot_can_apply(f, ap))
        for i in range(10):
            Fix.objects.create(site=self.site, page=self.page, kind="image_alt", target=str(i), new_value="v", status="verified", decided_by="you")
        self.assertTrue(trust("image_alt")["unlocked"])
        self.assertTrue(autopilot_can_apply(f, ap))
        with override_settings(AUTOPILOT_PAUSED=True):
            self.assertFalse(autopilot_can_apply(f, ap), "the emergency stop didn't stop autopilot")

    def test_weekly_report(self):
        from core.tasks_autopilot import weekly_report
        from django.core import mail
        with override_settings(REPORT_EMAIL_TO=["jared@test.com"], EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
            self.assertIn("sent", weekly_report.apply().result)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Joe's Auto", mail.outbox[0].body)


# ------------------------------------------------------------------ screens and security

class ScreenTests(Base):
    def setUp(self):
        super().setUp()
        self.crawl()
        self.user = User.objects.create_superuser("jared", "", "correct-horse-battery")
        page = self.site.pages.get(url=f"{BASE}/")
        self.fix = Fix.objects.create(site=self.site, page=page, kind="title", new_value="Auto Repair in Kinston, NC | Joe's",
                                      validation=[{"check": "x", "ok": True, "hard": True}], reviewer_verdict="approve", confidence=0.9)

    def test_everything_requires_login(self):
        for url in ("/", f"/sites/{self.site.id}/", "/fixes/", "/google/", f"/sites/{self.site.id}/autopilot/"):
            self.assertEqual(self.client.get(url).status_code, 302, url)

    def test_every_screen_renders(self):
        self.client.force_login(self.user)
        s, p = self.site.id, self.site.pages.first().id
        for url in ("/", f"/sites/{s}/", f"/sites/{s}/?show=problems", f"/sites/{s}/issues/", f"/sites/{s}/issues/?code=orphan",
                    f"/pages/{p}/", f"/sites/{s}/profile/", f"/sites/{s}/google/", "/google/", "/fixes/",
                    f"/sites/{s}/fixes/", f"/sites/{s}/fixes/?tab=rejected", f"/sites/{s}/wordpress/",
                    f"/sites/{s}/autopilot/", "/report/", "/admin/core/fix/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_approve_and_reject(self):
        self.client.force_login(self.user)
        self.client.post(f"/fix/{self.fix.id}/", {"action": "approve"})
        self.fix.refresh_from_db()
        self.assertEqual((self.fix.status, self.fix.decided_by), ("approved", "you"))

    def test_edit_revalidates(self):
        self.client.force_login(self.user)
        self.client.post(f"/fix/{self.fix.id}/", {"action": "edit", "value": "W" * 80})
        self.fix.refresh_from_db()
        self.assertTrue(self.fix.human_edited)
        self.assertFalse(self.fix.passed_validation)
        self.client.post(f"/fix/{self.fix.id}/", {"action": "approve"})
        self.fix.refresh_from_db()
        self.assertEqual(self.fix.status, "proposed", "a fix that fails checks was approved")

    def test_no_open_redirect(self):
        self.client.force_login(self.user)
        r = self.client.post(f"/fix/{self.fix.id}/", {"action": "reject", "next": "https://evil.example/"})
        self.assertNotIn("evil", r["Location"])

    def test_login_throttle(self):
        for _ in range(8):
            self.client.post("/login/", {"username": "jared", "password": "wrong"})
        r = self.client.post("/login/", {"username": "jared", "password": "correct-horse-battery"})
        self.assertContains(r, "Too many failed attempts")


class NetGuardTests(TestCase):
    def test_direct_loads_refuse_private_addresses(self):
        from .netguard import BlockedAddress, SafeTransport, check_host
        for host in ("127.0.0.1", "10.0.0.5", "169.254.169.254", "redis", "localhost", "::1"):
            if host == "redis":
                continue  # not resolvable outside Docker
            with self.assertRaises(BlockedAddress, msg=host):
                check_host(host)
        check_host("93.184.216.34")  # public address is fine
        with self.assertRaises(httpx.ConnectError):
            httpx.Client(transport=SafeTransport()).get("http://169.254.169.254/latest/meta-data/")
        with self.settings(ALLOW_PRIVATE_CRAWL=True):
            check_host("127.0.0.1")


class StaticBuildTests(TestCase):
    def test_collectstatic_with_manifest_storage(self):
        """The Docker build runs collectstatic; a missing file referenced from CSS/JS would break the deploy."""
        import tempfile
        from django.core.management import call_command
        with tempfile.TemporaryDirectory() as root, self.settings(
                STATIC_ROOT=root,
                STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                          "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"}}):
            call_command("collectstatic", interactive=False, verbosity=0)


class RedesignTests(Base):
    """The Lavaflo-style shell: per-site tabs, honest counts, staff-only tabs hidden."""

    def setUp(self):
        super().setUp()
        from core.models import Fix, Issue, Page, Site
        self.site = Site.objects.create(name="Acme Brakes", url="https://acme.test/")
        pages = [Page.objects.create(site=self.site, url=f"https://acme.test/p{i}/", status_code=200) for i in range(3)]
        for p in pages:  # 3 pages x 2 issues each: a joined count would report 18, not 6
            Issue.objects.create(site=self.site, page=p, code="title_missing", severity=Issue.CRITICAL, title="Missing title")
            Issue.objects.create(site=self.site, page=p, code="meta_long", severity=Issue.WARNING, title="Long description")
        Fix.objects.create(site=self.site, page=pages[0], kind=Fix.TITLE, new_value="New title", validation=[])
        User.objects.create_user("chet", password="pw-12345-long")
        self.client.login(username="chet", password="pw-12345-long")

    def test_dashboard_counts_are_not_multiplied(self):
        r = self.client.get("/seo/")
        s = r.context["sites"][0]
        self.assertEqual((s.page_total, s.critical, s.warning, s.waiting), (3, 3, 3, 1))
        self.assertEqual(r.context["summary"]["waiting"], 1)

    def test_site_tabs_and_staff_only_links(self):
        r = self.client.get(f"/sites/{self.site.id}/")
        self.assertContains(r, 'class="sitebar"')
        self.assertContains(r, f"/sites/{self.site.id}/fixes/")
        self.assertNotContains(r, f"/sites/{self.site.id}/wordpress/")  # not staff
        self.assertEqual(r.context["nav_waiting"], 1)


class OperatorConsoleTests(Base):
    """/ops/: owners only; health readings; security actions and guards."""

    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("jared", "j@x.com", "pw-12345-long")
        self.team = User.objects.create_user("chet", "c@x.com", "pw-12345-long")

    def test_owners_only(self):
        self.client.login(username="chet", password="pw-12345-long")
        self.assertEqual(self.client.get("/ops/").status_code, 404)
        self.assertEqual(self.client.get("/ops/security/").status_code, 404)
        self.assertEqual(self.client.post("/ops/security/action/", {"do": "sign_out_everyone"}).status_code, 404)
        self.assertNotContains(self.client.get("/seo/"), "Server health")

    def test_health_page_and_reading(self):
        from core import ops
        from core.models import HealthSample
        ops.collect()
        self.assertEqual(HealthSample.objects.count(), 1)
        self.client.login(username="jared", password="pw-12345-long")
        r = self.client.get("/ops/")
        self.assertContains(r, "Uptime, 30 days")
        self.assertContains(r, "Database &amp; queue")
        self.assertEqual(self.client.get("/healthz").content, b"ok")

    def test_stale_heartbeat_is_flagged(self):
        from core import ops
        from core.models import HealthSample
        s = HealthSample.objects.create(up=True)
        HealthSample.objects.filter(pk=s.pk).update(taken_at=timezone.now() - timedelta(hours=1))
        with override_settings(CELERY_TASK_ALWAYS_EAGER=False):
            titles = [c["title"] for c in ops.report()["checks"] if c["level"] == "bad"]
        self.assertIn("Worker or scheduler has stopped", titles)

    def test_sign_in_record_and_lockout_event(self):
        from core.models import SecurityEvent
        for _ in range(8):
            self.client.post("/login/", {"username": "jared", "password": "wrong"})
        self.assertEqual(SecurityEvent.objects.filter(kind=SecurityEvent.LOGIN_FAILED).count(), 8)
        self.assertEqual(SecurityEvent.objects.filter(kind=SecurityEvent.LOCKED_OUT).count(), 1)
        cache.clear()
        self.client.post("/login/", {"username": "jared", "password": "pw-12345-long"})
        self.assertTrue(SecurityEvent.objects.filter(kind=SecurityEvent.LOGIN_OK, username="jared").exists())

    def test_block_ip_turns_address_away_and_not_yourself(self):
        from core.models import BlockedIP
        self.client.login(username="jared", password="pw-12345-long")
        self.client.post("/ops/security/action/", {"do": "block", "ip": "127.0.0.1"})
        self.assertFalse(BlockedIP.objects.exists())  # the test client's own address
        self.client.post("/ops/security/action/", {"do": "block", "ip": "203.0.113.7", "hours": "24"})
        self.assertTrue(BlockedIP.objects.filter(ip="203.0.113.7").exists())
        self.assertEqual(self.client.get("/", REMOTE_ADDR="203.0.113.7").status_code, 403)
        self.assertEqual(self.client.get("/healthz", REMOTE_ADDR="203.0.113.7").status_code, 200)

    def test_lock_user_and_last_owner_stays_open(self):
        self.client.login(username="jared", password="pw-12345-long")
        self.client.post("/ops/security/action/", {"do": "lock", "user": self.team.id})
        self.team.refresh_from_db()
        self.assertFalse(self.team.is_active)
        self.client.post("/ops/security/action/", {"do": "lock", "user": self.owner.id})
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.is_active)

    def test_lockdown_keeps_team_out_and_pauses_autopilot(self):
        from core import conf
        team = self.client_class()
        team.login(username="chet", password="pw-12345-long")
        self.client.login(username="jared", password="pw-12345-long")
        self.client.post("/ops/security/action/", {"do": "lockdown_on"})
        self.assertTrue(conf.get("AUTOPILOT_PAUSED"))
        self.assertRedirects(team.get("/"), "/login/?next=/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/seo/").status_code, 200)
        team.login(username="chet", password="pw-12345-long")
        self.assertEqual(team.get("/").status_code, 302)



class IndexSpeedTests(Base):
    """Google's view of each page: URL Inspection and PageSpeed, turned into ordinary issues."""

    def setUp(self):
        super().setUp()
        self.crawl()
        acct = GoogleAccount.objects.create(email="j@x.com", refresh_token_enc=encrypt("r"), access_token_enc=encrypt("a"),
                                            access_expires_at=timezone.now() + timedelta(hours=1))
        GoogleLink.objects.create(site=self.site, account=acct, gsc_property="sc-domain:joesauto.test")
        self.site.refresh_from_db()

    def _google(self, handler):
        google.TRANSPORT = httpx.MockTransport(handler)

    def test_index_check_flags_unindexed_key_pages(self):
        from core.index_speed import check_index
        from core.checks import run_checks

        def handler(req):
            url = json.loads(req.content)["inspectionUrl"]
            indexed = url.endswith("/brakes/")
            return httpx.Response(200, json={"inspectionResult": {"indexStatusResult": {
                "verdict": "PASS" if indexed else "NEUTRAL",
                "coverageState": "Submitted and indexed" if indexed else "Crawled - currently not indexed",
                "pageFetchState": "SUCCESSFUL", "googleCanonical": url, "lastCrawlTime": "2026-12-01T10:00:00Z"}}})
        self._google(handler)
        out = check_index(self.site)
        self.assertGreater(out["checked"], 0)
        brakes = self.site.pages.get(url=f"{BASE}/brakes/")
        self.assertEqual(brakes.index_verdict, "PASS")
        run_checks(self.site)
        codes = set(self.site.issues.values_list("code", flat=True))
        self.assertIn("not_indexed", codes)
        self.assertFalse(self.site.issues.filter(page=brakes, code="not_indexed").exists())
        # Fresh results aren't asked again within the week.
        self.assertEqual(check_index(self.site)["checked"], 0)

    def test_index_check_stops_at_quota(self):
        from core.index_speed import check_index
        self._google(lambda r: httpx.Response(429, json={}))
        out = check_index(self.site)
        self.assertEqual(out["checked"], 0)
        self.assertIn("limit", out["error"])

    def test_speed_check_reads_field_and_lab_data(self):
        from core.checks import run_checks
        from core.index_speed import check_speed
        body = {"loadingExperience": {"overall_category": "SLOW", "metrics": {
                    "LARGEST_CONTENTFUL_PAINT_MS": {"percentile": 4300}, "INTERACTION_TO_NEXT_PAINT": {"percentile": 310},
                    "CUMULATIVE_LAYOUT_SHIFT_SCORE": {"percentile": 12}}},
                "lighthouseResult": {"categories": {"performance": {"score": 0.41}}, "audits": {
                    "render-blocking-resources": {"title": "Eliminate render-blocking resources", "score": 0.2,
                                                  "details": {"overallSavingsMs": 1800}},
                    "uses-webp-images": {"title": "Serve images in modern formats", "score": 0.5, "metricSavings": {"LCP": 900}},
                    "fine": {"title": "Fine", "score": 1}}}}
        self._google(lambda r: httpx.Response(200, json=body))
        with override_settings(SPEED_PAGES_PER_SITE=2):
            out = check_speed(self.site)
        self.assertEqual(out["checked"], 2)
        home = self.site.pages.get(url=f"{BASE}/")
        self.assertEqual((home.psi_score, home.psi_field, home.psi_lcp_ms, home.psi_cls), (41, "SLOW", 4300, 0.12))
        self.assertEqual(home.psi_opportunities[0]["title"], "Eliminate render-blocking resources")
        run_checks(self.site)
        self.assertTrue(self.site.issues.filter(page=home, code="cwv_poor").exists())
        User.objects.create_user("chet", password="pw-12345-long")
        self.client.login(username="chet", password="pw-12345-long")
        self.assertContains(self.client.get(f"/pages/{home.id}/"), "Eliminate render-blocking resources")

    def test_overview_shows_google_panel(self):
        User.objects.create_user("chet", password="pw-12345-long")
        self.client.login(username="chet", password="pw-12345-long")
        r = self.client.get(f"/sites/{self.site.id}/")
        self.assertContains(r, "In Google")
        self.assertContains(r, "Test speed now")


class NewFixTypeTests(Base):
    """Internal links, links through redirects, 301s for missing pages, and canonicals."""

    def setUp(self):
        super().setUp()
        self.crawl()
        self.site.profile, self.site.profile_confirmed = dict(PROFILE), True
        self.site.save()

    def test_validator_for_internal_link(self):
        ctx = {"content": "We replace brake pads and rotors for drivers in Kinston.", "headings": ["Brake pads"],
               "target": f"{BASE}/brakes/", "url": f"{BASE}/", "live_urls": [f"{BASE}/brakes/"]}
        self.assertFalse(failures(validate("internal_link", "brake pads and rotors", ctx)))
        self.assertTrue(failures(validate("internal_link", "click here", ctx)))
        self.assertTrue(failures(validate("internal_link", "ceramic brake pads", ctx)))   # not on the page
        self.assertTrue(failures(validate("internal_link", "Brake", ctx)))               # one word

    def test_link_sources_are_on_topic_and_not_already_linking(self):
        from core.fixer import link_sources
        orphan = self.site.pages.get(url=f"{BASE}/orphan/")
        orphan.topic, orphan.title = "engine diagnostics", "Engine diagnostics in Kinston"
        orphan.save()
        sources = link_sources(self.site, orphan)
        self.assertTrue(sources)
        self.assertEqual(sources[0].url, f"{BASE}/")   # the homepage talks about engine diagnostics
        brakes = self.site.pages.get(url=f"{BASE}/brakes/")
        self.assertNotIn(f"{BASE}/", [p.url for p in link_sources(self.site, brakes)])  # already links to /brakes/

    def test_internal_link_fix_points_at_the_source_page(self):
        from core import fixer
        orphan = self.site.pages.get(url=f"{BASE}/orphan/")
        orphan.topic, orphan.title, orphan.page_type = "engine diagnostics", "Engine diagnostics", "service"
        orphan.save()
        live = [(p.url, p.title) for p in self.site.pages.filter(status_code=200, redirect_to="") if not p.is_noindex]

        def propose(kind, ctx, feedback=None):
            return {"value": "engine diagnostics", "rationale": "Names the service.", "rules_cited": ["google.anchor-text"], "confidence": 0.85}
        with mock.patch.object(ai_fix, "propose", side_effect=propose), \
                mock.patch.object(ai_fix, "review", return_value={"decision": "approve", "reason": "ok"}):
            fix = fixer._propose_internal_link(self.site, orphan, "orphan", [], live)
        self.assertEqual((fix.kind, fix.page.url, fix.target, fix.new_value), ("internal_link", f"{BASE}/", orphan.url, "engine diagnostics"))
        self.assertEqual(fix.status, "proposed")
        self.assertEqual(fix.risk, "approval")  # human-only for now

    def test_code_only_fixes_are_made_with_ai_off(self):
        from core.fixer import generate_fixes
        old = self.site.pages.get(url=f"{BASE}/brakes/")
        Page = old.__class__
        hop = Page.objects.create(site=self.site, url=f"{BASE}/old-brakes/", status_code=301, redirect_to=f"{BASE}/brakes/")
        home = self.site.pages.get(url=f"{BASE}/")
        home.internal_links = [*home.internal_links, {"url": hop.url, "text": "Old"}]
        home.save()
        from core.checks import run_checks
        run_checks(self.site)
        with override_settings(ANTHROPIC_API_KEY=""):
            generate_fixes(self.site)
        f = Fix.objects.get(site=self.site, kind="redirected_link")
        self.assertEqual((f.page.url, f.target, f.new_value, f.status), (home.url, hop.url, f"{BASE}/brakes/", "proposed"))
        self.assertEqual(f.risk, "approval")  # on the homepage, so it always waits for you
        self.assertFalse(Fix.objects.filter(site=self.site, kind__in=["title", "internal_link"]).exists())

    def test_missing_page_with_links_gets_a_redirect_proposal(self):
        from core import fixer
        missing = self.site.pages.get(url=f"{BASE}/missing/")
        self.assertEqual(missing.status_code, 404)
        self.assertIn((missing, "redirect_301"), [(p, k) for p, k, *_ in fixer.candidates(self.site)])

    def test_new_kinds_need_plugin_13_then_apply_and_verify(self):
        from core.views_fixes import after_approval
        wp = FakeWordPress()
        connector.TRANSPORT = httpx.MockTransport(wp.handler)
        SiteConnector.objects.create(site=self.site, secret_enc=encrypt(SECRET))
        self.site.refresh_from_db()
        connector.test_connection(self.site)
        home = self.site.pages.get(url=f"{BASE}/")
        missing = self.site.pages.get(url=f"{BASE}/missing/")
        ok = [{"check": "x", "ok": True, "hard": True}]
        link = Fix.objects.create(site=self.site, page=home, kind="internal_link", target=f"{BASE}/orphan/",
                                  new_value="engine diagnostics", validation=ok, status="approved", decided_by="you")
        after_approval(link)
        link.refresh_from_db()
        self.assertEqual(link.status, "failed")
        self.assertIn("1.3.0", link.error)

        wp.version = "1.3.0"
        connector.test_connection(self.site)
        self.site.crawl_via = "direct"  # the fake site has no /fetch route
        self.site.save(update_fields=["crawl_via"])
        self.site.refresh_from_db()
        redirect = Fix.objects.create(site=self.site, page=missing, kind="redirect_301", old_value=missing.url,
                                      new_value=f"{BASE}/brakes/", validation=ok, status="approved", decided_by="you")
        canon = Fix.objects.create(site=self.site, page=home, kind="canonical", new_value=home.url,
                                   validation=ok, status="approved", decided_by="you")
        link2 = Fix.objects.create(site=self.site, page=home, kind="internal_link", target=f"{BASE}/orphan/",
                                   new_value="engine diagnostics", validation=ok, status="approved", decided_by="you")
        for f in (redirect, canon, link2):
            after_approval(f)
            f.refresh_from_db()
            self.assertEqual(f.status, "verified", f"{f.kind}: {f.error}")
        connector.rollback_fix(redirect, "test")
        self.assertNotIn("/missing/", wp.redirects)


class ManualFixTests(Base):
    """Fix it yourself: you pick the destination, code still checks it, and it never counts toward autopilot."""

    def setUp(self):
        super().setUp()
        self.crawl()
        User.objects.create_user("chet", password="pw-12345-long")
        self.client.login(username="chet", password="pw-12345-long")

    def test_manual_redirect_is_checked_and_approved(self):
        from core.outcomes import trust
        r = self.client.post(f"/sites/{self.site.id}/fixes/add/", {"kind": "redirect_301", "from": "/missing/", "to": f"{BASE}/brakes/"})
        self.assertEqual(r.status_code, 302)
        f = Fix.objects.get(site=self.site, kind="redirect_301")
        self.assertEqual((f.old_value, f.new_value, f.status, f.decided_by), (f"{BASE}/missing/", f"{BASE}/brakes/", "approved", "manual"))
        self.assertEqual(trust("redirect_301")["approved"], 0)

    def test_manual_redirect_of_unknown_address_and_bad_destination(self):
        self.client.post(f"/sites/{self.site.id}/fixes/add/", {"kind": "redirect_301", "from": "/gone-forever/", "to": "/brakes/"})
        self.assertTrue(Fix.objects.filter(kind="redirect_301", old_value=f"{BASE}/gone-forever/").exists())
        before = Fix.objects.count()
        self.client.post(f"/sites/{self.site.id}/fixes/add/", {"kind": "redirect_301", "from": "/missing/", "to": "/not-a-page/"})
        self.assertEqual(Fix.objects.count(), before)  # failed "Destination is a live page"
        self.client.post(f"/sites/{self.site.id}/fixes/add/", {"kind": "redirect_301", "from": "/brakes/", "to": "/"})
        self.assertEqual(Fix.objects.count(), before)  # live pages can't be redirected from here

    def test_manual_broken_link_replacement_and_remove(self):
        home = self.site.pages.get(url=f"{BASE}/")
        self.client.post(f"/sites/{self.site.id}/fixes/add/", {"kind": "broken_link", "page": home.id, "target": "/missing/", "to": "REMOVE"})
        f = Fix.objects.get(kind="broken_link", page=home)
        self.assertEqual((f.target, f.new_value), (f"{BASE}/missing/", "REMOVE"))

    def test_issue_shortcuts_prefill_the_form(self):
        from core.checks import run_checks
        run_checks(self.site)
        home = self.site.pages.get(url=f"{BASE}/")
        r = self.client.get(f"/pages/{home.id}/")
        self.assertContains(r, "manual=broken_link")
        r = self.client.get(f"/sites/{self.site.id}/fixes/?manual=broken_link&page={home.id}&target={BASE}/missing/")
        self.assertContains(r, 'id="add" open')


class ChecklistTests(Base):
    """Monthly technical SEO checklists: one per site, auto-ticked only where autopilot is on."""

    def setUp(self):
        super().setUp()
        self.crawl()
        self.me = User.objects.create_user("chet", password="pw-12345-long", is_staff=True, first_name="Chet")
        self.client.login(username="chet", password="pw-12345-long")

    def test_month_list_follows_the_sites_tier(self):
        from core import checklists
        from core.models import ChecklistTemplateItem
        active = ChecklistTemplateItem.objects.filter(active=True)
        cl = checklists.for_month(self.site)  # new sites start on Essentials
        self.assertEqual(cl.entries.count(), active.filter(tier="essentials").count())
        self.assertEqual(set(cl.entries.values_list("tier", flat=True)), {"essentials"})
        self.assertEqual(checklists.for_month(self.site).id, cl.id)  # one per site per month
        self.assertTrue(active.filter(tier="growth").exists() and active.filter(tier="authority").exists())

    def test_changing_tier_updates_this_months_list(self):
        from core import checklists
        from core.models import ChecklistTemplateItem
        cl = checklists.for_month(self.site)
        done = cl.entries.first()
        self.client.post(f"/checklist/item/{done.id}/", {"do": "toggle"})
        self.client.post(f"/sites/{self.site.id}/seo-tier/", {"tier": "authority"})
        self.site.refresh_from_db()
        self.assertEqual(self.site.seo_tier, "authority")
        self.assertEqual(cl.entries.count(), ChecklistTemplateItem.objects.filter(active=True).count())
        self.client.post(f"/sites/{self.site.id}/seo-tier/", {"tier": "growth"})
        self.assertFalse(cl.entries.filter(tier="authority").exists())
        self.assertTrue(cl.entries.filter(id=done.id, done_at__isnull=False).exists())  # ticked work stays

    def test_auto_checks_only_tick_with_autopilot_on(self):
        from core import checklists
        cl = checklists.for_month(self.site)
        status = checklists.refresh(self.site, cl)
        broken = cl.entries.get(auto_check="broken_links")
        self.assertFalse(status[broken.id][0])            # the fake site has a broken link
        passing = [e for e in cl.entries.exclude(auto_check="") if status[e.id][0]]
        self.assertTrue(passing)
        p = passing[0]
        p.refresh_from_db()
        self.assertIsNone(p.done_at)                      # without autopilot it waits for a person
        Autopilot.objects.create(site=self.site, enabled=True)
        self.site.refresh_from_db()
        checklists.refresh(self.site, cl)
        p.refresh_from_db()
        self.assertTrue(p.done_at and p.done_auto)
        broken.refresh_from_db()
        self.assertIsNone(broken.done_at)

    def test_tick_assign_and_my_items(self):
        from core import checklists
        cl = checklists.for_month(self.site)
        e = cl.entries.filter(auto_check="").first()
        self.client.post(f"/checklist/item/{e.id}/", {"do": "assign", "assignee": self.me.id})
        from django.utils.html import escape
        self.assertContains(self.client.get("/checklists/"), escape(e.title))
        self.client.post(f"/checklist/item/{e.id}/", {"do": "toggle"})
        e.refresh_from_db()
        self.assertEqual((bool(e.done_at), e.done_by, e.done_auto), (True, self.me, False))
        self.assertContains(self.client.get(f"/sites/{self.site.id}/checklist/"), "Done by Chet")

    def test_assignees_carry_over_and_new_items_join_this_month(self):
        from datetime import date

        from core import checklists
        from core.models import ChecklistEntry, SiteChecklist
        old = SiteChecklist.objects.create(site=self.site, month=date(2020, 1, 1))
        t = checklists.ChecklistTemplateItem.objects.filter(active=True, tier="essentials").first()
        ChecklistEntry.objects.create(checklist=old, template=t, title=t.title, assignee=self.me)
        cl = checklists.for_month(self.site)
        self.assertEqual(cl.entries.get(template=t).assignee, self.me)
        self.client.post("/checklists/edit/", {"do": "add", "title": "Check new blog posts have a focus keyword",
                                               "category": "rankings", "tier": "essentials"})
        self.assertTrue(cl.entries.filter(title="Check new blog posts have a focus keyword").exists())
        self.client.post("/checklists/edit/", {"do": "add", "title": "Authority-only task", "category": "local", "tier": "authority"})
        self.assertFalse(cl.entries.filter(title="Authority-only task").exists())  # this site is on Essentials

    def test_template_editing_is_staff_only(self):
        User.objects.create_user("tristan", password="pw-12345-long")
        self.client.login(username="tristan", password="pw-12345-long")
        self.assertNotEqual(self.client.get("/checklists/edit/").status_code, 200)
        self.assertEqual(self.client.get(f"/sites/{self.site.id}/checklist/").status_code, 200)


class TechChecksTests(Base):
    """robots.txt changes, llms.txt, AI crawlers, plain-text contact details, mixed content."""

    def setUp(self):
        super().setUp()
        self.crawl()

    def test_ai_bot_parsing(self):
        from core.site_tech import blocked_ai_bots
        txt = "User-agent: *\nDisallow: /wp-admin/\n\nUser-agent: GPTBot\nDisallow: /\n\nUser-agent: ClaudeBot\nAllow: /\n"
        self.assertEqual(blocked_ai_bots(txt), ["GPTBot"])
        self.assertEqual(blocked_ai_bots("User-agent: *\nDisallow: /\n"), [])  # a blanket block isn't an AI rule

    def test_robots_change_and_contact_details_become_issues(self):
        from core.checks import run_checks
        from core.site_tech import check_site_tech
        self.site.profile = {**PROFILE, "phone": "(252) 555-0101"}
        self.site.save()
        check_site_tech(self.site)
        first = self.site.tech
        self.assertTrue(first["robots_found"])
        self.assertFalse(first["llms_txt"])
        self.site.tech = {**first, "robots_hash": "something-else", "robots_text": "User-agent: *\nDisallow:\n"}
        self.site.save()
        check_site_tech(self.site)
        self.assertTrue(self.site.tech["robots_changed_at"])
        run_checks(self.site)
        codes = set(self.site.issues.values_list("code", flat=True))
        self.assertIn("robots_changed", codes)
        self.assertIn("llms_missing", codes)

    def test_mixed_content_found_by_analyzer(self):
        from core.analyzer import extract
        html = '<html><body><img src="http://x.test/a.jpg" alt="a"><script src="https://x.test/b.js"></script></body></html>'
        self.assertEqual(extract(html, "https://x.test/", "x.test")["mixed_content"], ["http://x.test/a.jpg"])


class RankingFlagTests(Base):
    def test_drops_striking_and_ctr(self):
        from datetime import date, timedelta

        from core import rankings
        from core.models import PageDaily, QueryStat
        end = date(2026, 12, 10)
        for i in range(56):
            d = end - timedelta(days=i)
            pos = 12.0 if i < 28 else 4.0   # recent 28 days much worse
            PageDaily.objects.create(site=self.site, url=f"{BASE}/brakes/", date=d, clicks=1, impressions=10, position=pos)
        QueryStat.objects.create(site=self.site, url=f"{BASE}/brakes/", query="brake repair kinston", clicks=6, impressions=300, position=9.4)  # 2%: normal for spot 9
        QueryStat.objects.create(site=self.site, url=f"{BASE}/", query="auto repair kinston", clicks=3, impressions=900, position=2.1)
        f = rankings.flags(self.site)
        self.assertEqual(f["drops"][0]["url"], f"{BASE}/brakes/")
        self.assertEqual(f["drops"][0]["change"], 8.0)
        self.assertEqual([s["query"] for s in f["striking"]], ["brake repair kinston"])
        self.assertEqual([s["query"] for s in f["ctr"]], ["auto repair kinston"])  # 0.3% at spot 2

    def test_ranking_tasks_never_tick_themselves(self):
        from core import checklists
        from core.models import QueryStat
        QueryStat.objects.create(site=self.site, url=f"{BASE}/", query="x y", clicks=0, impressions=50, position=9)
        Autopilot.objects.create(site=self.site, enabled=True)
        self.site.seo_tier = "growth"
        self.site.save()
        cl = checklists.for_month(self.site)
        status = checklists.refresh(self.site, cl)
        e = cl.entries.get(auto_check="striking")
        self.assertIsNone(status[e.id][0])
        e.refresh_from_db()
        self.assertIsNone(e.done_at)
        self.assertEqual(checklists.link_for(self.site, "rankings"), f"/sites/{self.site.id}/rankings/")
        self.assertTrue(checklists.link_for(self.site, "gsc_pages").startswith("https://search.google.com/search-console/index"))


class MonthlyReportTests(Base):
    def setUp(self):
        super().setUp()
        self.crawl()
        self.me = User.objects.create_user("chet", password="pw-12345-long", first_name="Chet")
        self.client.login(username="chet", password="pw-12345-long")

    def test_build_check_and_send(self):
        from datetime import date

        from django.core import mail

        from core.models import MonthlyReport, PageDaily
        PageDaily.objects.create(site=self.site, url=f"{BASE}/", date=date(2026, 11, 5), clicks=40, impressions=900, position=6.0)
        PageDaily.objects.create(site=self.site, url=f"{BASE}/", date=date(2026, 10, 5), clicks=20, impressions=700, position=8.0)
        url = f"/sites/{self.site.id}/report/action/"
        self.client.post(url, {"m": "2026-11", "do": "build"})
        rep = MonthlyReport.objects.get(site=self.site, month=date(2026, 11, 1))
        self.assertEqual(rep.data["search"]["clicks"]["now"], 40)
        self.assertEqual(rep.data["search"]["clicks"]["change"]["pct"], 100)
        self.assertIn("40 clicks", rep.summary)  # AI off: the plain template
        self.client.post(url, {"m": "2026-11", "do": "send"})
        self.assertEqual(len(mail.outbox), 0)  # not approved yet
        self.client.post(url, {"m": "2026-11", "do": "approve"})
        self.client.post(url, {"m": "2026-11", "do": "send"})
        self.assertEqual(len(mail.outbox), 0)  # no client email yet
        self.client.post(url, {"m": "2026-11", "do": "emails", "emails": "owner@joesauto.test"})
        self.client.post(url, {"m": "2026-11", "do": "send"})
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["owner@joesauto.test"])
        self.assertIn("November 2026", mail.outbox[0].subject)
        rep.refresh_from_db()
        self.assertEqual((rep.status, rep.approved_by), ("sent", self.me))
        r = self.client.get(f"/sites/{self.site.id}/report/?m=2026-11")
        self.assertContains(r, "Sent")

    def test_editing_after_approval_needs_another_check(self):
        from datetime import date

        from core.models import MonthlyReport
        url = f"/sites/{self.site.id}/report/action/"
        self.client.post(url, {"m": "2026-11", "do": "build"})
        self.client.post(url, {"m": "2026-11", "do": "approve"})
        self.client.post(url, {"m": "2026-11", "do": "save", "summary": "New words.", "next_steps": ""})
        rep = MonthlyReport.objects.get(site=self.site, month=date(2026, 11, 1))
        self.assertEqual((rep.status, rep.summary), ("draft", "New words."))
        self.assertContains(self.client.get("/reports/?m=2026-11"), "Needs a check")


@override_settings(STORAGES={"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                            "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
class TeamTests(TestCase):
    """Invites by email, and restoring or deleting removed people."""

    def setUp(self):
        self.owner = User.objects.create_superuser("jared", "jared@gearboost.test", "pw-12345-long")
        self.client.login(username="jared", password="pw-12345-long")

    def _invite(self, email="tristan@gearboost.test", **extra):
        from django.core import mail
        self.client.post("/settings/invites/", {"email": email, "name": "Tristan Lee", **extra})
        return re.search(r"https?://\S+/invite/[\w-]+/", mail.outbox[-1].body).group(0)

    def test_invite_email_lets_them_pick_a_login_once(self):
        from django.core import mail
        from core.models import Invite
        url = self._invite(is_staff="on")
        self.assertEqual(mail.outbox[-1].to, ["tristan@gearboost.test"])
        inv = Invite.objects.get()
        self.assertNotIn(url.rstrip("/").rsplit("/", 1)[1], inv.token_hash)  # only a hash is stored
        self.client.logout()
        page = self.client.get(url)
        self.assertContains(page, "Join the team")
        self.assertContains(page, 'value="tristan"')
        r = self.client.post(url, {"first_name": "Tristan", "last_name": "Lee", "username": "tristan",
                                   "password": "orange-tractor-42", "password2": "orange-tractor-42"})
        self.assertRedirects(r, "/", fetch_redirect_response=False)
        u = User.objects.get(username="tristan")
        self.assertEqual((u.email, u.is_staff, u.is_superuser), ("tristan@gearboost.test", True, False))
        self.assertTrue(u.check_password("orange-tractor-42"))
        self.client.logout()
        self.assertContains(self.client.get(url), "Already used", status_code=410)

    def test_bad_expired_and_replaced_links_dont_work(self):
        from core.models import Invite
        old = self._invite()
        new = self._invite()  # inviting the same address again replaces the first link
        self.assertEqual(Invite.objects.count(), 1)
        self.client.logout()
        self.assertEqual(self.client.get(old).status_code, 404)
        self.assertEqual(self.client.get("/invite/nonsense/").status_code, 404)
        Invite.objects.update(expires_at=timezone.now() - timedelta(minutes=1))
        r = self.client.post(new, {"first_name": "T", "username": "t", "password": "orange-tractor-42",
                                   "password2": "orange-tractor-42"})
        self.assertEqual(r.status_code, 410)
        self.assertFalse(User.objects.filter(username="t").exists())

    def test_resend_and_cancel(self):
        from core.models import Invite
        first = self._invite()
        inv = Invite.objects.get()
        self.client.post(f"/settings/invites/{inv.id}/", {"do": "resend"})
        from django.core import mail
        second = re.search(r"https?://\S+/invite/[\w-]+/", mail.outbox[-1].body).group(0)
        self.assertNotEqual(first, second)
        self.client.post(f"/settings/invites/{inv.id}/", {"do": "cancel"})
        self.assertFalse(Invite.objects.exists())
        self.client.logout()
        self.assertEqual(self.client.get(second).status_code, 404)

    def test_only_staff_can_invite_and_join_checks_passwords(self):
        User.objects.create_user("moe", password="pw-12345-long")
        self.client.login(username="moe", password="pw-12345-long")
        self.client.post("/settings/invites/", {"email": "x@y.test"})
        from core.models import Invite
        self.assertFalse(Invite.objects.exists())
        self.client.login(username="jared", password="pw-12345-long")
        url = self._invite()
        self.client.logout()
        r = self.client.post(url, {"first_name": "T", "username": "jared", "password": "orange-tractor-42",
                                   "password2": "different-one-99"})
        self.assertContains(r, "That username is taken")
        self.assertContains(r, "don&#x27;t match")

    def test_link_is_shown_to_copy(self):
        self._invite()
        self.assertContains(self.client.get("/settings/"), "/invite/")
        self.assertNotContains(self.client.get("/settings/"), 'id="invite-url"')  # shown once

    def test_restore_and_delete_for_good(self):
        from core.models import Fix  # noqa: F401  (past work keeps working without the person)
        aymen = User.objects.create_user("aymen", password="pw-12345-long")
        self.client.post(f"/settings/users/{aymen.id}/delete/", {"confirm": "aymen"})
        self.assertTrue(User.objects.filter(id=aymen.id).exists())  # must be removed first
        self.client.post(f"/settings/users/{aymen.id}/remove/")
        self.assertContains(self.client.get("/settings/"), "Removed people (1)")
        self.client.post(f"/settings/users/{aymen.id}/restore/")
        aymen.refresh_from_db()
        self.assertTrue(aymen.is_active)
        self.client.post(f"/settings/users/{aymen.id}/remove/")
        self.client.post(f"/settings/users/{aymen.id}/delete/", {"confirm": "wrong"})
        self.assertTrue(User.objects.filter(id=aymen.id).exists())
        self.client.post(f"/settings/users/{aymen.id}/delete/", {"confirm": "Aymen"})
        self.assertFalse(User.objects.filter(id=aymen.id).exists())

    def test_staff_cant_touch_owners_or_themselves(self):
        boss = User.objects.create_superuser("boss", "b@x.test", "pw-12345-long", is_active=False)
        User.objects.create_user("tristan", password="pw-12345-long", is_staff=True)
        self.client.login(username="tristan", password="pw-12345-long")
        self.client.post(f"/settings/users/{boss.id}/restore/")
        self.client.post(f"/settings/users/{boss.id}/delete/", {"confirm": "boss"})
        boss.refresh_from_db()
        self.assertFalse(boss.is_active)
        self.client.post(f"/settings/users/{self.owner.id}/remove/")
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.is_active)

    def test_edit_a_person(self):
        moe = User.objects.create_user("moe", "moe@old.test", "pw-12345-long")
        self.client.post(f"/settings/users/{moe.id}/edit/", {"first_name": "Moe", "last_name": "K",
                                                             "email": "moe@gearboost.test", "is_staff": "on"})
        moe.refresh_from_db()
        self.assertEqual((moe.get_full_name(), moe.email, moe.is_staff), ("Moe K", "moe@gearboost.test", True))
        self.client.post(f"/settings/users/{moe.id}/edit/", {"first_name": "Moe", "email": "moe@gearboost.test"})
        moe.refresh_from_db()
        self.assertFalse(moe.is_staff)  # unticking takes it away
        self.client.post(f"/settings/users/{moe.id}/edit/", {"email": "jared@gearboost.test"})
        moe.refresh_from_db()
        self.assertEqual(moe.email, "moe@gearboost.test")  # can't take someone else's email

    def test_staff_cant_edit_themselves_or_owners(self):
        User.objects.create_user("tristan", password="pw-12345-long", is_staff=True)
        t = User.objects.get(username="tristan")
        self.client.login(username="tristan", password="pw-12345-long")
        self.client.post(f"/settings/users/{self.owner.id}/edit/", {"first_name": "X"})
        self.client.post(f"/settings/users/{t.id}/edit/", {"first_name": "T"})
        self.owner.refresh_from_db(); t.refresh_from_db()
        self.assertEqual((self.owner.first_name, t.first_name, t.is_staff), ("", "", True))


# ------------------------------------------------------------------ clients with more than one site

class MultiDomainTests(Base):
    """One business, two WordPress sites (main site + shop subdomain), sharing Google properties."""

    def setUp(self):
        super().setUp()
        from core.models import Client
        self.gcm = Client.objects.create(name="God's Country Maples")
        self.main = Site.objects.create(name="God's Country Maples", url="https://godscountrymaples.test/", client=self.gcm)
        self.shop = Site.objects.create(name="God's Country Maples Shop", url="https://shop.godscountrymaples.test/", client=self.gcm)
        self.acct = google.save_account("jared@test.com", "rt", "at", 3600)

    def test_property_guesses_cover_a_shop_on_a_subdomain(self):
        props = ["sc-domain:godscountrymaples.test", "https://shop.godscountrymaples.test/", "sc-domain:joesauto.test"]
        # The shop's own URL-prefix property wins; without it, the parent domain property covers the shop.
        self.assertEqual(google.guess_gsc_property(props, "shop.godscountrymaples.test"), "https://shop.godscountrymaples.test/")
        self.assertEqual(google.guess_gsc_property(props[:1], "shop.godscountrymaples.test"), "sc-domain:godscountrymaples.test")
        # The main site never picks the shop's URL-prefix property just because its name contains the domain.
        self.assertEqual(google.guess_gsc_property(props[1:], "godscountrymaples.test"), "")
        ga4 = [{"id": "properties/7", "name": "GCM"}]
        self.assertEqual(google.guess_ga4_property(ga4, {"properties/7": {"godscountrymaples.test"}}, "shop.godscountrymaples.test"), ga4[0])
        self.assertIsNone(google.guess_ga4_property(ga4, {"properties/7": {"godscountrymaples.test"}}, "maples.test"))

    def test_a_shared_search_console_property_is_split_by_site(self):
        from core.tasks_google import _sync_gsc
        day = (date.today() - timedelta(days=5)).isoformat()
        rows = {("page", "date"): [{"keys": ["https://godscountrymaples.test/giveaway/", day], "clicks": 4, "impressions": 40, "position": 3},
                                   {"keys": ["https://shop.godscountrymaples.test/product/syrup/", day], "clicks": 9, "impressions": 90, "position": 2},
                                   {"keys": ["https://blog.godscountrymaples.test/post/", day], "clicks": 1, "impressions": 5, "position": 8}],
                ("page", "query"): [{"keys": ["https://shop.godscountrymaples.test/product/syrup/", "maple syrup"], "clicks": 9, "impressions": 90, "position": 2}]}
        with mock.patch.object(google, "search_analytics", lambda a, p, s, e, dims, **k: rows[tuple(dims)]):
            start, end = date.today() - timedelta(days=30), date.today() - timedelta(days=3)
            _sync_gsc(self.main, self.acct, "sc-domain:godscountrymaples.test", start, end)
            _sync_gsc(self.shop, self.acct, "sc-domain:godscountrymaples.test", start, end)
        main_urls = set(PageDaily.objects.filter(site=self.main).values_list("url", flat=True))
        shop_urls = set(PageDaily.objects.filter(site=self.shop).values_list("url", flat=True))
        # Each site gets its own pages; a host no Query Rocket site owns stays with the property's site, as before.
        self.assertEqual(main_urls, {"https://godscountrymaples.test/giveaway/", "https://blog.godscountrymaples.test/post/"})
        self.assertEqual(shop_urls, {"https://shop.godscountrymaples.test/product/syrup/"})
        self.assertFalse(self.main.query_stats.exists())
        self.assertEqual(self.shop.query_stats.get().query, "maple syrup")

    def test_a_shared_ga4_property_is_split_by_host_name(self):
        from core.models import AnalyticsDaily
        from core.tasks_google import _sync_ga4
        GoogleLink.objects.create(site=self.main, account=self.acct, ga4_property="properties/7")
        GoogleLink.objects.create(site=self.shop, account=self.acct, ga4_property="properties/7")
        d = (date.today() - timedelta(days=4)).strftime("%Y%m%d")
        calls = []

        def landing(acct, prop, start, end, with_host=False):
            calls.append(with_host)
            row = lambda path, host, n: {"dimensionValues": [{"value": d}, {"value": path}, {"value": host}],
                                         "metricValues": [{"value": str(n)}, {"value": str(n)}, {"value": "1"}]}
            return [row("/", "www.godscountrymaples.test", 10), row("/", "shop.godscountrymaples.test", 25)]
        with mock.patch.object(google, "ga4_landing_pages", landing):
            start, end = date.today() - timedelta(days=30), date.today()
            _sync_ga4(self.main, self.acct, "properties/7", start, end)
            _sync_ga4(self.shop, self.acct, "properties/7", start, end)
        self.assertEqual(calls, [True, True], "a shared property must be pulled with the host name")
        self.assertEqual(AnalyticsDaily.objects.get(site=self.main, path="/").sessions, 10)
        self.assertEqual(AnalyticsDaily.objects.get(site=self.shop, path="/").sessions, 25)

    def test_results_show_a_client_s_sites_together(self):
        from django.http import QueryDict
        from core import explore
        from core.models import AnalyticsDaily
        end = date.today() - timedelta(days=explore.SEARCH_LAG)
        PageDaily.objects.create(site=self.main, url="https://godscountrymaples.test/", date=end, clicks=4, impressions=40, position=3)
        PageDaily.objects.create(site=self.shop, url="https://shop.godscountrymaples.test/", date=end, clicks=6, impressions=60, position=2)
        PageDaily.objects.create(site=self.site, url=f"{BASE}/", date=end, clicks=100, impressions=1000, position=1)
        AnalyticsDaily.objects.create(site=self.shop, path="/", date=end, sessions=8, key_events=2)
        p = explore.parse(QueryDict(f"site=c{self.gcm.id}&range=7"))
        self.assertEqual((p.client, p.site), (self.gcm, None))
        kpis = {k["key"]: k["value"] for k in explore.overview(p)["kpis"]}
        self.assertEqual((kpis["clicks"], kpis["impressions"], kpis["sessions"]), (10, 100, 8), "other clients leaked in")
        rows = explore.pages(explore.parse(QueryDict(f"site=c{self.gcm.id}&report=pages&range=7")))["rows"]
        self.assertEqual(sorted(r["site"] for r in rows), ["God's Country Maples", "God's Country Maples Shop"])
        User.objects.create_user("jared", password="pw-12345-long")
        self.client.login(username="jared", password="pw-12345-long")
        page = self.client.get(f"/results/?site=c{self.gcm.id}")
        self.assertContains(page, "God&#x27;s Country Maples (2 sites)")
        self.assertContains(page, f'value="c{self.gcm.id}" selected')
        csv = self.client.get(f"/results/?site=c{self.gcm.id}&format=csv")
        self.assertIn("gods-country-maples", csv["Content-Disposition"])

    def test_sites_are_grouped_from_the_add_form_and_the_google_page(self):
        from core.models import Client
        User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")
        self.client.login(username="jared", password="pw-12345-long")
        with mock.patch("core.views.start_crawl"):
            self.client.post("/seo/", {"name": "Maple Blog", "url": "https://blog.godscountrymaples.test/", "max_pages": 50,
                                   "client_name": "  God's Country   Maples "})
        blog = Site.objects.get(name="Maple Blog")
        self.assertEqual(blog.client, self.gcm, "an existing client is reused, not duplicated")
        r = self.client.post(f"/sites/{self.site.id}/google/", {"action": "client", "client": "Joe's Garages"})
        self.assertEqual(r.status_code, 302)
        self.site.refresh_from_db()
        self.assertEqual(self.site.client.name, "Joe's Garages")
        # Moving it under another client removes the emptied one; moving it out (empty name) gives it its own again.
        self.client.post(f"/sites/{self.site.id}/google/", {"action": "client", "client": "God's Country Maples"})
        self.assertFalse(Client.objects.filter(name="Joe's Garages").exists(), "an empty client is cleaned up")
        self.client.post(f"/sites/{self.site.id}/google/", {"action": "client", "client": ""})
        self.site.refresh_from_db()
        self.assertEqual(self.site.client.name, "Joe's Auto")
        self.assertEqual(self.gcm.sites.count(), 3, "main, shop and the blog stay together")
        # A new site with no client named gets a client of its own.
        with mock.patch("core.views.start_crawl"):
            self.client.post("/seo/", {"name": "Fulton Mower", "url": "https://fultonmower.test/", "max_pages": 50})
        self.assertEqual(Site.objects.get(name="Fulton Mower").client.name, "Fulton Mower")

    def test_links_to_the_client_s_other_site_are_checked_against_its_crawl(self):
        from core.models import Page
        from core.validators import validate_link
        Page.objects.create(site=self.shop, url="https://shop.godscountrymaples.test/product/syrup/", status_code=200)
        ctx = {"url": "https://godscountrymaples.test/giveaway/", "live_urls": []}
        ok = validate_link("https://shop.godscountrymaples.test/product/syrup/", ctx)
        self.assertTrue(all(c["ok"] for c in ok), ok)
        self.assertIn("shop.godscountrymaples.test", ok[0]["check"])
        gone = validate_link("https://shop.godscountrymaples.test/product/gone/", ctx)
        self.assertFalse(gone[0]["ok"])


class AgencyClientTests(Base):
    """Agencies (GearBoost, a white-label partner) hold clients; a client's plan, checklist and report are one."""

    def setUp(self):
        super().setUp()
        from core.models import Agency, ChecklistTemplateItem, Client
        self.partner = Agency.objects.get_or_create(name="Cache Copy & SEO")[0]   # the migration creates both
        self.gearboost = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.gcm = Client.objects.create(name="God's Country Maples", agency=self.partner)
        self.main = Site.objects.create(name="God's Country Maples", url="https://godscountrymaples.test/", client=self.gcm,
                                        report_emails="owner@gcm.test")
        self.shop = Site.objects.create(name="GCM Shop", url="https://shop.godscountrymaples.test/", client=self.gcm)
        self.gcm.main_site = self.main
        self.gcm.save()
        joe = Client.objects.create(name="Joe's Auto", agency=self.gearboost, main_site=self.site)
        self.site.client = joe
        self.site.save()
        ChecklistTemplateItem.objects.all().delete()
        ChecklistTemplateItem.objects.create(title="Check redirects", category="technical", order=10)
        ChecklistTemplateItem.objects.create(title="Post to Google Business Profile", category="local", order=20)
        ChecklistTemplateItem.objects.create(title="Build two citations", category="offpage", tier="growth", order=30)
        self.user = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")
        self.client.login(username="jared", password="pw-12345-long")

    def test_business_wide_tasks_are_on_the_main_site_only_and_one_checklist_shows_both(self):
        from core import checklists
        main_titles = set(checklists.for_month(self.main).entries.values_list("title", flat=True))
        shop_titles = set(checklists.for_month(self.shop).entries.values_list("title", flat=True))
        self.assertEqual(main_titles, {"Check redirects", "Post to Google Business Profile"})
        self.assertEqual(shop_titles, {"Check redirects"})
        r = self.client.get(f"/sites/{self.shop.id}/checklist/")
        self.assertRedirects(r, f"/sites/{self.main.id}/checklist/", fetch_redirect_response=False)
        page = self.client.get(f"/sites/{self.main.id}/checklist/").content.decode()
        self.assertEqual(page.count("Check redirects</div>"), 2, "the per-site task shows once for each site")
        self.assertEqual(page.count("Post to Google Business Profile</div>"), 1)
        self.assertIn("shop.godscountrymaples.test", page)
        home = self.client.get("/checklists/").content.decode()
        home = home[home.index('class="panel site-list"'):]  # the sidebar lists every site anyway
        self.assertIn("2 sites", home)
        self.assertNotIn(">GCM Shop<", home)

    def test_one_plan_per_client(self):
        from core import checklists
        checklists.for_month(self.main), checklists.for_month(self.shop)
        self.client.post(f"/sites/{self.shop.id}/seo-tier/", {"tier": "growth"})
        self.main.refresh_from_db(); self.shop.refresh_from_db()
        self.assertEqual((self.main.seo_tier, self.shop.seo_tier), ("growth", "growth"))
        self.assertIn("Build two citations", checklists.for_month(self.main).entries.values_list("title", flat=True))
        self.assertNotIn("Build two citations", checklists.for_month(self.shop).entries.values_list("title", flat=True))

    def test_one_report_covers_every_site(self):
        from core import reports
        from core.models import AnalyticsDaily, MonthlyReport
        month = reports.previous_month()
        PageDaily.objects.create(site=self.main, url="https://godscountrymaples.test/giveaway/", date=month, clicks=4, impressions=40, position=3)
        PageDaily.objects.create(site=self.shop, url="https://shop.godscountrymaples.test/product/syrup/", date=month, clicks=9, impressions=90, position=2)
        AnalyticsDaily.objects.create(site=self.shop, path="/", date=month, sessions=7)
        rep = reports.build_report(self.shop, month)
        self.assertEqual(rep.site, self.main, "the client's report lives on its main site")
        self.assertEqual((rep.data["search"]["clicks"]["now"], rep.data["search"]["sessions"]["now"]), (13, 7))
        self.assertEqual(rep.data["top_pages"][0]["path"], "shop.godscountrymaples.test/product/syrup/")
        self.assertEqual(rep.data["business"], "God's Country Maples")
        self.assertEqual(MonthlyReport.objects.count(), 1)
        r = self.client.get(f"/sites/{self.shop.id}/report/")
        self.assertEqual(r.status_code, 302)
        self.assertIn(f"/sites/{self.main.id}/report/", r["Location"])
        html, text = reports.render_email(rep)
        self.assertIn("websites in", text)
        home = self.client.get("/reports/").content.decode()
        self.assertIn("2 sites", home)

    def test_dashboard_groups_by_agency_and_client(self):
        page = self.client.get("/seo/").content.decode()
        page = page[page.index('class="panel site-list"'):]
        self.assertLess(page.index("Cache Copy &amp; SEO"), page.index("God&#x27;s Country Maples"))
        self.assertIn("2 sites", page)
        only = self.client.get(f"/seo/?agency={self.gearboost.id}").content.decode()
        only = only[only.index('class="panel site-list"'):]
        self.assertIn("joesauto.test", only)
        self.assertNotIn("shop.godscountrymaples.test", only)

    def test_clients_page_manages_agencies_main_site_and_plan(self):
        from core.models import Agency
        self.client.post("/clients/", {"do": "add_agency", "name": "Another Partner"})
        self.assertTrue(Agency.objects.filter(name="Another Partner").exists())
        r = self.client.post("/clients/", {"do": "client", "client": self.gcm.id, "name": "God's Country Maples",
                                           "agency": self.gearboost.id, "main_site": self.shop.id, "tier": "authority"})
        self.assertEqual(r.status_code, 302)
        self.gcm.refresh_from_db(); self.shop.refresh_from_db()
        self.assertEqual((self.gcm.agency, self.gcm.main, self.shop.seo_tier), (self.gearboost, self.shop, "authority"))
        self.assertTrue(self.shop.is_client_main)
        self.client.post("/clients/", {"do": "delete_agency", "agency": self.gearboost.id})
        self.assertTrue(Agency.objects.filter(id=self.gearboost.id).exists(), "an agency with clients isn't removed")
        self.assertContains(self.client.get("/clients/"), "Cache Copy &amp; SEO")

    def test_results_for_a_whole_agency(self):
        from django.http import QueryDict
        from core import explore
        end = date.today() - timedelta(days=explore.SEARCH_LAG)
        PageDaily.objects.create(site=self.main, url="https://godscountrymaples.test/", date=end, clicks=4, impressions=40, position=3)
        PageDaily.objects.create(site=self.shop, url="https://shop.godscountrymaples.test/", date=end, clicks=6, impressions=60, position=2)
        PageDaily.objects.create(site=self.site, url=f"{BASE}/", date=end, clicks=100, impressions=1000, position=1)
        p = explore.parse(QueryDict(f"site=a{self.partner.id}&range=7"))
        kpis = {k["key"]: k["value"] for k in explore.overview(p)["kpis"]}
        self.assertEqual(kpis["clicks"], 10)
        page = self.client.get(f"/results/?site=a{self.partner.id}")
        self.assertContains(page, f'value="a{self.partner.id}" selected')

    def test_migration_gives_every_site_a_client(self):
        from importlib import import_module
        from django.apps import apps as live_apps
        from core.models import Client
        lone = Site.objects.create(name="Lone Site", url="https://lone.test/")
        import_module("core.migrations.0021_clients_and_agencies").every_site_gets_a_client(live_apps, None)
        lone.refresh_from_db()
        self.assertEqual((lone.client.name, lone.client.main), ("Lone Site", lone))
        self.assertTrue(Client.objects.filter(name="Lone Site").count() == 1)


class AreaAccessTests(Base):
    """Areas (SEO, Local, CRM...): per client by plan, per server by go-live switch, per person by team access."""

    def setUp(self):
        super().setUp()
        from core.models import Agency, Client
        self.cc = Agency.objects.get_or_create(name="Cache Copy & SEO")[0]
        self.gcm = Client.objects.create(name="God's Country Maples", agency=self.cc)
        self.main = Site.objects.create(name="GCM", url="https://godscountrymaples.test/", client=self.gcm)
        self.shop = Site.objects.create(name="GCM Shop", url="https://shop.godscountrymaples.test/", client=self.gcm)
        self.gcm.main_site = self.main
        self.gcm.save()
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")
        self.tristan = User.objects.create_user("tristan", "t@test.com", "pw-12345-long", is_staff=True)

    def test_seo_only_person_stays_in_seo(self):
        from core import areas
        areas.set_user_areas(self.tristan, ["seo"])
        self.client.force_login(self.tristan)
        self.assertEqual(self.client.get(f"/sites/{self.main.id}/").status_code, 200)
        self.assertEqual(self.client.get(f"/sites/{self.main.id}/fixes/").status_code, 200)
        r = self.client.get(f"/sites/{self.main.id}/map/")
        self.assertEqual(r.status_code, 403)
        self.assertContains(r, "Local isn't one of your areas", status_code=403)
        page = self.client.get(f"/sites/{self.main.id}/").content.decode()
        self.assertNotIn(f"/sites/{self.main.id}/map/", page)
        self.assertNotIn('class="areas"', page)  # one area: no area tabs at all
        self.assertEqual(self.client.get("/seo/").status_code, 200)
        self.assertEqual(self.client.get("/account/").status_code, 200)

    def test_each_app_is_separate_and_open_in_goes_to_the_main_site(self):
        self.client.force_login(self.owner)
        page = self.client.get(f"/sites/{self.shop.id}/").content.decode()
        self.assertNotIn('class="areas"', page, "no strip of areas: each app has its own pages")
        self.assertIn("Query Rocket", page)
        menu = page[page.index('class="open-in"'):]
        menu = menu[:menu.index("</details>")]
        self.assertIn(f'href="/sites/{self.main.id}/map/"', menu, "Local lives on the main site")
        self.assertIn("Local Rocket", menu)
        switch = page[page.index('class="app-menu"'):page.index('class="jump"')]
        self.assertIn("Rocket HQ", switch)
        self.assertIn("shop.godscountrymaples.test", page)  # site picker
        self.assertEqual(self.client.get(f"/sites/{self.main.id}/map/").status_code, 200)

    def test_client_plan_and_server_switch_decide_tabs(self):
        from core import areas
        self.gcm.areas = ["seo"]
        self.gcm.save()
        self.assertEqual(areas.client_keys(self.gcm), ["seo"])
        self.client.force_login(self.owner)
        self.assertNotIn('class="areas"', self.client.get(f"/sites/{self.main.id}/").content.decode())
        self.client.post("/clients/", {"do": "client", "client": self.gcm.id, "name": self.gcm.name, "agency": self.cc.id,
                                       "areas_form": "1", "areas": ["local", "crm", "bogus"]})
        self.gcm.refresh_from_db()
        self.assertEqual(self.gcm.areas, ["seo", "local", "crm"])
        self.assertEqual(areas.client_keys(self.gcm), ["seo", "local"], "CRM isn't built yet, so it never shows")
        self.client.post("/clients/", {"do": "areas_live", "live": []})
        self.assertEqual(areas.client_keys(self.gcm), ["seo"], "Local switched off for the server")
        self.client.force_login(self.tristan)
        self.client.post("/clients/", {"do": "areas_live", "live": ["local"]})
        self.assertEqual(areas.live_keys(), {"seo"}, "only owners switch areas on")

    def test_only_owners_change_areas_and_invites_carry_them(self):
        from core import areas, invites
        from core.models import Invite
        self.client.force_login(self.owner)
        self.client.post(f"/settings/users/{self.tristan.id}/edit/", {"first_name": "Tristan", "email": "t@test.com",
                                                                      "is_staff": "on", "areas": ["seo"]})
        self.assertEqual(areas.user_keys(self.tristan), {"seo"})
        other = User.objects.create_user("moe", "m@test.com", "pw-12345-long", is_staff=True)
        self.client.force_login(other)
        self.client.post(f"/settings/users/{self.tristan.id}/edit/", {"first_name": "Tristan", "email": "t@test.com",
                                                                      "is_staff": "on", "areas": ["seo", "local"]})
        self.assertEqual(areas.user_keys(self.tristan), {"seo"}, "a non-owner can't widen access")
        with mock.patch.object(invites, "send", return_value=False):
            self.client.post("/settings/invites/", {"email": "new@test.com", "areas": ["seo", "local"]})
        self.assertEqual(Invite.objects.get(email="new@test.com").areas, ["seo", "local"])
        self.client.force_login(self.owner)
        with mock.patch.object(invites, "send", return_value=False):
            self.client.post("/settings/invites/", {"email": "aymen@test.com", "areas": ["seo"]})
        inv = Invite.objects.get(email="aymen@test.com")
        self.assertEqual(inv.areas, ["seo"])
        self.client.logout()
        token = invites.new_token(inv)
        inv.save()
        self.client.post(f"/invite/{token}/", {"username": "aymen", "first_name": "Aymen", "last_name": "",
                                               "password": "a-long-password-1", "password2": "a-long-password-1"})
        self.assertEqual(areas.user_keys(User.objects.get(username="aymen")), {"seo"})

    def test_rail_lists_each_client_once(self):
        self.client.force_login(self.owner)
        page = self.client.get("/seo/").content.decode()
        rail = page[page.index('<div class="nav-label">Clients</div>'):page.index("</nav>", page.index('<div class="nav-label">Clients</div>'))]
        self.assertEqual(rail.count("God&#x27;s Country Maples"), 1)
        jump = page[page.index('class="jump-index"'):]
        self.assertIn("shop.godscountrymaples.test", jump)  # in the jump search terms
        self.assertIn('data-jump-area="Local"', jump)

    def test_new_area_apps_are_guarded_by_namespace(self):
        from types import SimpleNamespace

        from core import areas
        self.assertEqual(areas.page_area(SimpleNamespace(namespace="crm", url_name="contacts")), "crm")
        self.assertIsNone(areas.page_area(SimpleNamespace(namespace="billing", url_name="home")))
        self.assertIsNone(areas.page_area(SimpleNamespace(namespace="", url_name="settings")))
        self.assertEqual(areas.page_area(SimpleNamespace(namespace="", url_name="site_fixes")), "seo")


class PlansAndAreaChecklistTests(Base):
    """Marketing plans (templates and each client's copy), checklists per area, and closing out a month."""

    def setUp(self):
        super().setUp()
        from core.models import Agency, ChecklistTemplateItem, Client
        ChecklistTemplateItem.objects.all().delete()
        ChecklistTemplateItem.objects.create(title="Check redirects", category="technical", order=10)
        ChecklistTemplateItem.objects.create(title="Reply to new reviews", area="local", category="general", order=20)
        self.cc = Agency.objects.get_or_create(name="Cache Copy & SEO")[0]
        self.gcm = Client.objects.create(name="God's Country Maples", agency=self.cc)
        self.main = Site.objects.create(name="GCM", url="https://godscountrymaples.test/", client=self.gcm)
        self.shop = Site.objects.create(name="GCM Shop", url="https://shop.godscountrymaples.test/", client=self.gcm)
        self.gcm.main_site = self.main
        self.gcm.save()
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")
        self.tristan = User.objects.create_user("tristan", "t@test.com", "pw-12345-long", is_staff=True)
        self.client.force_login(self.owner)

    def entries(self, site, **kw):
        from core import checklists
        return list(checklists.for_month(site).entries.filter(**kw).values_list("title", flat=True))

    def test_each_area_has_its_own_checklist_and_local_lives_on_the_main_site(self):
        self.assertEqual(sorted(self.entries(self.main)), ["Check redirects", "Reply to new reviews"])
        self.assertEqual(self.entries(self.shop), ["Check redirects"])
        seo = self.client.get(f"/sites/{self.main.id}/checklist/").content.decode()
        self.assertIn("Check redirects", seo)
        self.assertNotIn("Reply to new reviews", seo)
        local = self.client.get(f"/sites/{self.main.id}/checklist/?area=local").content.decode()
        self.assertIn("Reply to new reviews", local)
        self.assertIn("Monthly Local checklist", local)
        # Tristan (SEO only) can't open or tick Local tasks.
        from core import areas
        from core.models import ChecklistEntry
        areas.set_user_areas(self.tristan, ["seo"])
        self.client.force_login(self.tristan)
        self.assertEqual(self.client.get(f"/sites/{self.main.id}/checklist/?area=local").status_code, 403)
        e = ChecklistEntry.objects.get(title="Reply to new reviews")
        self.assertEqual(self.client.post(f"/checklist/item/{e.id}/", {"do": "toggle"}).status_code, 403)
        e.refresh_from_db()
        self.assertIsNone(e.done_at)
        home = self.client.get("/checklists/").content.decode()
        self.assertNotIn("Local 0/1", home)

    def test_removing_an_area_from_the_plan_drops_its_open_tasks(self):
        from core import plans
        self.entries(self.main)
        self.gcm.areas = ["seo"]
        self.gcm.save()
        plans.sync_client(self.gcm)
        self.assertEqual(self.entries(self.main), ["Check redirects"])

    def test_template_applied_to_a_client_becomes_tasks_and_edits_follow(self):
        from core.models import ChecklistEntry, PlanTemplate
        from billing.models import ClientBilling
        r = self.client.post("/plans/", {"name": "Growth + Social"})
        t = PlanTemplate.objects.get(name="Growth + Social")
        self.assertRedirects(r, f"/plans/{t.id}/", fetch_redirect_response=False)
        self.client.post(f"/plans/{t.id}/", {
            "name": "Growth + Social", "price": "600", "tier": "growth", "areas": ["local", "social"],
            "c_id": ["", ""], "c_area": ["local", "seo"], "c_what": ["Google Business Profile posts", "Blog posts"],
            "c_count": ["1", "2"], "c_per": ["week", "month"], "c_who": ["", str(self.tristan.id)]})
        t.refresh_from_db()
        self.assertEqual(t.price_cents, 60000)
        self.assertEqual([c["what"] for c in t.commitments], ["Google Business Profile posts", "Blog posts"])
        # Partner client: the plan applies, the price doesn't (billed wholesale).
        r = self.client.post(f"/clients/{self.gcm.id}/plan/", {"do": "apply", "template": t.id}, follow=True)
        self.assertContains(r, "is on Growth + Social")
        self.gcm.refresh_from_db()
        self.main.refresh_from_db()
        self.assertEqual((self.gcm.areas, self.main.seo_tier), (["seo", "local", "social"], "growth"))
        self.assertFalse(ClientBilling.objects.filter(client=self.gcm).exists())
        blog = ChecklistEntry.objects.get(plan_key__gt="", area="seo")
        self.assertEqual((blog.title, blog.assignee_id, blog.category), ("Blog posts: 2 this month", self.tristan.id, "plan"))
        gbp = ChecklistEntry.objects.get(plan_key__gt="", area="local")
        self.assertTrue(gbp.title.startswith("Google Business Profile posts: "))
        self.assertIn("1 a week", gbp.help)
        self.assertFalse(ChecklistEntry.objects.filter(checklist__site=self.shop, plan_key__gt="").exists())
        # Tailor the client's copy: change the count, drop the GBP line. The task follows; the template doesn't change.
        plan = self.gcm.plan
        blog_c = next(c for c in plan.commitments if c["area"] == "seo")
        self.client.post(f"/clients/{self.gcm.id}/plan/", {
            "do": "save", "name": "GCM custom", "tier": "growth", "areas": ["local"],
            "c_id": [blog_c["id"]], "c_area": ["seo"], "c_what": ["Blog posts"], "c_count": ["4"], "c_per": ["month"], "c_who": [""]})
        blog.refresh_from_db()
        self.assertEqual(blog.title, "Blog posts: 4 this month")
        self.assertFalse(ChecklistEntry.objects.filter(id=gbp.id).exists())
        t.refresh_from_db()
        self.assertEqual(len(t.commitments), 2)

    def test_direct_client_gets_the_plan_price_when_none_is_set(self):
        from billing.models import ClientBilling
        from core.models import Agency, Client, PlanTemplate
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        joe = Client.objects.create(name="Joe's Auto", agency=gb, main_site=self.site)
        self.site.client = joe
        self.site.save()
        t = PlanTemplate.objects.create(name="Local Starter", price_cents=45000, areas=["seo", "local"])
        self.client.post(f"/clients/{joe.id}/plan/", {"do": "apply", "template": t.id})
        self.assertEqual(ClientBilling.objects.get(client=joe).price_cents, 45000)
        t2 = PlanTemplate.objects.create(name="Bigger", price_cents=90000)
        r = self.client.post(f"/clients/{joe.id}/plan/", {"do": "apply", "template": t2.id}, follow=True)
        self.assertContains(r, "Kept their price")
        self.assertEqual(ClientBilling.objects.get(client=joe).price_cents, 45000)

    def test_new_client_can_start_on_a_plan(self):
        from core.models import ChecklistEntry, Client, PlanTemplate
        t = PlanTemplate.objects.create(name="Local Starter", areas=["seo", "local"], seo_tier="growth",
                                        commitments=[{"id": "k1", "area": "local", "what": "Review requests sent", "count": 20, "per": "month"}])
        with mock.patch("core.views.start_crawl"):
            self.client.post("/seo/", {"name": "Martin Mulch", "url": "https://martinmulch.test/", "max_pages": 100, "plan": t.id})
        c = Client.objects.get(name="Martin Mulch")
        self.assertEqual(c.plan.template, t)
        self.assertEqual(c.main.seo_tier, "growth")
        self.assertTrue(ChecklistEntry.objects.filter(checklist__site=c.main, title="Review requests sent: 20 this month").exists())

    def test_close_out_records_progress_and_gates_billing(self):
        from core import checklists
        from core.models import ChecklistEntry
        month = checklists.month_start()
        for s in (self.main, self.shop):
            checklists.for_month(s)
        st = checklists.closeout_status(self.gcm, month)
        self.assertFalse(st["ok"])
        self.assertIn("not closed out", st["reason"])
        ChecklistEntry.objects.filter(title="Check redirects").update(done_at=timezone.now())  # 2 of 3 = 66%
        r = self.client.post(f"/sites/{self.shop.id}/checklist/close-out/", {"month": f"{month:%Y-%m}"}, follow=True)
        self.assertContains(r, "won&#x27;t be billed until 75%")
        st = checklists.closeout_status(self.gcm, month)
        self.assertEqual((st["closed"], st["pct"], st["ok"]), (True, 66, False))
        ChecklistEntry.objects.update(done_at=timezone.now())
        self.assertTrue(checklists.closeout_status(self.gcm, month)["ok"])
        page = self.client.get(f"/sites/{self.main.id}/checklist/").content.decode()
        self.assertIn("is closed out", page)
        self.client.post(f"/sites/{self.main.id}/checklist/close-out/", {"month": f"{month:%Y-%m}", "do": "reopen"})
        self.assertFalse(checklists.closeout_status(self.gcm, month)["closed"])
        self.client.force_login(User.objects.create_user("aymen", "a@test.com", "pw-12345-long"))
        r = self.client.post(f"/sites/{self.main.id}/checklist/close-out/", {"month": f"{month:%Y-%m}"})
        self.assertNotEqual(r.status_code, 200)
        self.assertFalse(checklists.closeout_status(self.gcm, month)["closed"], "only staff close out months")
