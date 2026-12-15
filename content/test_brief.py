import json

import httpx
from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from core.models import Agency, AppSettings, Client, Site

from . import brief
from .models import Brief, Item

STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


def article(title, extra, words=400):
    filler = " ".join(["Brake pads wear down and brake rotors need checking when you hear squealing."] * (words // 12))
    return (f"<html><head><title>{title}</title></head><body><nav>Home About Contact</nav><article><h1>{title}</h1>"
            f"<h2>How much does brake repair cost?</h2><p>{filler} {extra}</p><h2>Signs you need new brake pads</h2>"
            f"<p>Average brake repair cost depends on the brake caliper and labor. {filler}</p></article><footer>Copyright</footer></body></html>")


SERP = {"organic": [{"position": 1, "link": "https://a.test/brakes", "title": "Brake repair cost guide"},
                    {"position": 2, "link": "https://b.test/brake-cost", "title": "What brakes cost"},
                    {"position": 3, "link": "https://www.youtube.com/watch?v=1", "title": "Video"},
                    {"position": 4, "link": "https://c.test/pads", "title": "Pads and rotors"}],
        "peopleAlsoAsk": [{"question": "How long do brake pads last?"}], "relatedSearches": [{"query": "brake repair near me"}]}
PAGES = {"https://a.test/brakes": article("Brake repair cost guide", "Rotor resurfacing is cheaper than replacement."),
         "https://b.test/brake-cost": article("What brakes cost", "Rotor resurfacing saves money.", 600),
         "https://c.test/pads": article("Pads and rotors", "Ceramic pads last longer.", 800)}


@override_settings(STORAGES=STATIC, SERP_API_KEY="k-test")
class BriefTests(TestCase):
    def setUp(self):
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.joe = Client.objects.create(name="Joe's Auto", agency=gb, areas=["seo", "content"])
        self.site = Site.objects.create(name="Joe's", url="https://joesauto.com/", client=self.joe)
        self.joe.main_site = self.site
        self.joe.save()
        app = AppSettings.load()
        app.areas_live = ["seo", "content"]
        app.save()
        from core import conf
        conf.clear()
        from datetime import date
        self.item = Item.objects.create(client=self.joe, kind=Item.BLOG, title="Brake repair cost", focus_keyword="brake repair cost", due=date(2026, 12, 20))
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")
        brief.SERP_TRANSPORT = httpx.MockTransport(lambda r: httpx.Response(200, json=SERP))
        brief.TRANSPORT = httpx.MockTransport(lambda r: httpx.Response(200, text=PAGES.get(str(r.url), ""), headers={"content-type": "text/html"})
                                              if str(r.url) in PAGES else httpx.Response(404))
        self.addCleanup(setattr, brief, "TRANSPORT", None)
        self.addCleanup(setattr, brief, "SERP_TRANSPORT", None)

    def test_brief_from_the_top_results(self):
        self.client.force_login(self.owner)
        r = self.client.post(f"/content/items/{self.item.id}/brief/", {"keyword": "brake repair cost"})
        d = r.json()
        self.assertEqual(d["status"], "ready", d)
        terms = [t["term"] for t in d["terms"]]
        self.assertIn("brake pads", terms)
        self.assertIn("rotor resurfacing", terms)
        self.assertNotIn("copyright", " ".join(terms))   # footers are left out
        self.assertNotIn("home", terms)
        self.assertIn("How long do brake pads last?", d["questions"])
        self.assertIn("How much does brake repair cost?", d["questions"])
        skipped = [x for x in d["results"] if not x["ok"]]
        self.assertEqual(skipped[0]["skip"], "Not an article (video, social or shop)")
        self.assertTrue(d["words"]["low"] <= d["words"]["median"] <= d["words"]["high"])

    def test_pasted_links_work_without_a_search_key(self):
        with override_settings(SERP_API_KEY=""):
            from core import conf
            conf.clear()
            self.client.force_login(self.owner)
            r = self.client.post(f"/content/items/{self.item.id}/brief/", {"keyword": "brake repair cost"})
            self.assertTrue(r.json()["need_urls"])
            r = self.client.post(f"/content/items/{self.item.id}/brief/", {"keyword": "brake repair cost", "urls": "https://a.test/brakes\nhttps://b.test/brake-cost"})
        self.assertEqual(r.json()["status"], "ready")
        self.assertEqual(Brief.objects.get().results[0]["url"], "https://a.test/brakes")

    def test_the_editor_has_the_brief_tab(self):
        self.client.force_login(self.owner)
        page = self.client.get(f"/content/items/{self.item.id}/")
        self.assertContains(page, 'data-tab="brief"')
        self.assertContains(page, "qr-brief.js")
