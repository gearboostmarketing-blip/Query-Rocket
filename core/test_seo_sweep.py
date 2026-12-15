"""After splitting the platform into separate apps, every Query Rocket page must still open, for owners and for an
SEO-only teammate, and keep its own navigation."""
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import get_resolver, URLPattern, URLResolver

from core import areas
from core.models import Agency, AppSettings, Client, Fix, Issue, Page, Site

STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
SKIP = {"logout", "healthz", "invite_accept", "service_worker", "manifest"}


def core_get_routes(patterns=None, prefix="", ns=""):
    """Every named route in the project (every app), with its full path pattern."""
    out = []
    for p in (get_resolver().url_patterns if patterns is None else patterns):
        if isinstance(p, URLResolver):
            if p.namespace in ("admin",):
                continue
            out += core_get_routes(p.url_patterns, prefix + str(p.pattern), p.namespace or ns)
        elif isinstance(p, URLPattern) and p.name and p.name not in SKIP:
            out.append((f"{ns}:{p.name}" if ns else p.name, prefix + str(p.pattern)))
    return out


@override_settings(STORAGES=STATIC)
class SeoSweepTests(TestCase):
    def setUp(self):
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.c = Client.objects.create(name="Joe's Auto", agency=gb, areas=["seo", "local"])
        self.site = Site.objects.create(name="Joe's", url="https://joesauto.test/", client=self.c)
        self.shop = Site.objects.create(name="Joe's shop", url="https://shop.joesauto.test/", client=self.c)
        self.c.main_site = self.site
        self.c.save()
        self.page = Page.objects.create(site=self.site, url="https://joesauto.test/brakes/", status_code=200, title="Brakes")
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")
        self.tristan = User.objects.create_user("tristan", "t@test.com", "pw-12345-long", is_staff=True)
        areas.set_user_areas(self.tristan, ["seo"])

    def url(self, pattern):
        u = "/" + pattern.lstrip("^")
        u = u.replace("<int:site_id>", str(self.site.id)).replace("<int:page_id>", str(self.page.id)).replace("<int:client_id>", str(self.c.id))
        return u if "<" not in u else None

    def sweep(self, user):
        self.client.raise_request_exception = False
        self.client.force_login(user)
        bad, checked = [], 0
        for name, pattern in core_get_routes():
            u = self.url(pattern)
            if not u:
                continue
            r = self.client.get(u)
            checked += 1
            if r.status_code >= 500:
                exc = getattr(r, "exc_info", None)
                bad.append((name, u, r.status_code, repr(exc[1])[:160] if exc else ""))
        self.assertGreater(checked, 25)
        self.assertEqual(bad, [])

    def test_every_page_opens_for_the_owner(self):
        self.sweep(self.owner)

    def test_every_page_opens_for_an_seo_teammate(self):
        self.sweep(self.tristan)

    def test_query_rocket_keeps_its_pages_and_tabs(self):
        self.client.force_login(self.tristan)
        page = self.client.get(f"/sites/{self.site.id}/").content.decode()
        for label in ("Overview", "Fixes", "Checklist", "Report", "Issues &amp; pages", "AI visibility", "AIEO", "Google", "Autopilot", "WordPress", "Results"):
            self.assertIn(f">{label}", page, label)
        self.assertIn("shop.joesauto.test", page, "site picker for multi-site clients")
        for label in ("All clients", "Fix queue", "Results", "Google data", "Reports", "Checklists"):
            self.assertIn(f">{label}<", page, label)
        self.assertIn("Query Rocket", page)
        self.assertNotIn("Lead Rocket", page)
        r = self.client.get("/")
        self.assertRedirects(r, "/seo/", fetch_redirect_response=False)
        self.assertContains(self.client.get("/clients/"), "Joe&#x27;s Auto")
        self.assertIn('href="/clients/"', self.client.get("/seo/").content.decode(), "teammates still reach Clients and Settings through Rocket HQ")
