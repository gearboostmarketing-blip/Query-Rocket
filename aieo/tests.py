from unittest import mock

import httpx
from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from core import areas, crawler
from core.models import AIAnswer, AIScan, Agency, ChecklistEntry, Client, Site

from . import actions, agent, readiness, score
from .models import Action, AgentRun, AgentTask, ReadinessCheck

STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}

GOOD = """<html><head><script type="application/ld+json">{"@context":"https://schema.org","@type":"AutoRepair","name":"Joe's",
"openingHours":"Mo-Fr 08:00-17:00"}</script></head><body><p>Call (570) 555-0100. Open Mon-Fri 8am to 5pm. Oil change from $49.</p>
<form><label for=n>Name</label><input id=n name=name><label for=e>Email</label><input id=e type=email autocomplete=email name=email>
<button>Send</button></form></body></html>"""
BAD = """<html><body><div onclick="go()">Get a quote</div><form><input name=name><input type=email name=email>
<div class="g-recaptcha"></div></form></body></html>"""


@override_settings(STORAGES=STATIC)
class AieoTests(TestCase):
    def setUp(self):
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.joe = Client.objects.create(name="Joe's Auto", agency=gb)
        self.site = Site.objects.create(name="Joe's Auto", url="https://joesauto.com/", client=self.joe,
                                        tech={"ai_bots_blocked": ["GPTBot", "PerplexityBot"]})
        self.joe.main_site = self.site
        self.joe.save()
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")

    def scan(self, rows):
        s = AIScan.objects.create(site=self.site, status=AIScan.DONE)
        for q, mentioned, cited, pos, cites, facts, others in rows:
            AIAnswer.objects.create(scan=s, prompt_text=q, engine="chatgpt", mentioned=mentioned, cited=cited, position=pos,
                                    citations=cites, wrong_facts=facts, businesses=others)
        return s

    def test_score_and_gaps(self):
        s = self.scan([
            ("best mechanic in middleburg", True, True, 1, ["https://joesauto.com/"], [], []),
            ("brake repair near me", False, False, None, ["https://www.yelp.com/biz/x", "https://pafixit.org/list"], ["Closes at 3pm"], ["Smith Auto"]),
            ("cheap oil change", False, False, None, ["yelp.com", "https://www.google.com/maps"], [], ["Smith Auto", "Quick Lube"]),
        ])
        sc = score.score(s)
        self.assertEqual((sc["mention_rate"], sc["cite_rate"]), (33, 33))
        self.assertEqual(sc["score"], round(50 / 3 + 30 / 3 + 20 / 3))
        g = score.gaps(s, ["joesauto.com"])
        self.assertEqual(g["sources"][0], ("yelp.com", 2))
        self.assertNotIn("google.com", dict(g["sources"]))
        self.assertEqual(g["competitors"][0], ("Smith Auto", 2))
        self.assertEqual(sorted(g["missing"]), ["brake repair near me", "cheap oil change"])

    def test_actions_from_a_scan_go_to_the_checklist(self):
        s = self.scan([("brake repair near me", False, False, None, ["yelp.com/a", "yelp.com/b"], ["Closes at 3pm"], [])])
        n = actions.from_scan(self.site, s)
        kinds = set(Action.objects.values_list("kind", flat=True))
        self.assertEqual(kinds, {"citation", "fact", "page", "access", "listing"})
        self.assertEqual(n, 6)  # yelp, the fact, the question, robots, Bing, Apple
        self.assertEqual(actions.from_scan(self.site, s), 0, "a second pass strengthens, never duplicates")
        self.assertEqual(Action.objects.get(kind="citation").weight, 4)
        self.client.force_login(self.owner)
        a = Action.objects.get(kind="fact")
        self.client.post(f"/aieo/sites/{self.site.id}/", {"do": "plan", "action": a.id})
        a.refresh_from_db()
        self.assertEqual(a.status, "planned")
        e = ChecklistEntry.objects.get(id=a.checklist_entry_id)
        self.assertEqual((e.area, e.category, e.checklist.site_id), ("seo", "agentic", self.site.id))
        r = self.client.get(f"/aieo/sites/{self.site.id}/")
        self.assertContains(r, "Get Joe&#x27;s Auto onto yelp.com")
        self.assertContains(r, "Let AI search engines read the site")


    def test_readiness_checks(self):
        good = {r["key"]: r["ok"] for r in readiness.analyze([("u", GOOD)], {})}
        self.assertTrue(all(good[k] for k in ("business_schema", "phone_text", "hours_text", "prices", "labels", "autocomplete", "captcha", "buttons", "ai_access")))
        bad = {r["key"]: r for r in readiness.analyze([("u", BAD)], {"ai_bots_blocked": ["GPTBot"]})}
        for k in ("ai_access", "business_schema", "labels", "autocomplete", "captcha", "buttons", "prices"):
            self.assertFalse(bad[k]["ok"], k)
        self.assertIn("2 unlabelled", bad["labels"]["detail"])

    def test_readiness_run_fetches_the_site(self):
        crawler.TRANSPORT = httpx.MockTransport(lambda r: httpx.Response(200, text=GOOD))
        try:
            check = readiness.run_check(self.site)
        finally:
            crawler.TRANSPORT = None
        self.assertEqual(check.error, "")
        self.assertGreater(check.score, 70)
        self.assertLess(check.score, 100)  # robots still blocks AI bots

    def test_agent_run_stops_at_send(self):
        class Fake(agent.Driver):
            submitted = False
            def __init__(self): self.log = []
            def open(self, url): self.log.append(("open", url))
            def snapshot(self): return "button 'Get a quote'\ntextbox 'Name'"
            def click(self, target):
                if target == "Send":
                    self.submitted = True
                    return True, "Pressed send (stopped before it went)"
                return True, ""
            def fill(self, target, value): return True, ""
            def choose(self, target, option): return True, ""
            def close(self): pass
        plan = iter([("click", {"target": "Get a quote"}), ("fill", {"target": "Name", "value": "Test Customer"}),
                     ("click", {"target": "Send"})])
        t = AgentTask.objects.create(site=self.site, goal="Request a quote")
        r = AgentRun.objects.create(task=t)
        with mock.patch.object(agent, "_decide", side_effect=lambda *a: next(plan)):
            agent.run(r, driver=Fake())
        r.refresh_from_db()
        self.assertEqual((r.status, r.blocked_submit, len(r.steps)), ("passed", True, 3))
        self.assertIn("stopped it before it went", r.summary)

    def test_agent_gives_up_and_says_where(self):
        class Stuck(agent.Driver):
            submitted = False
            def open(self, url): pass
            def snapshot(self): return "heading 'Welcome'"
            def click(self, target): return False, f"Nothing called “{target}” on the page"
            def close(self): pass
        t = AgentTask.objects.create(site=self.site, goal="Book an oil change")
        r = AgentRun.objects.create(task=t)
        steps = iter([("click", {"target": "Book now"}), ("finish", {"success": False, "summary": "No booking button anywhere."})])
        with mock.patch.object(agent, "_decide", side_effect=lambda *a: next(steps)):
            agent.run(r, driver=Stuck())
        r.refresh_from_db()
        self.assertEqual((r.status, r.summary), ("failed", "No booking button anywhere."))
        self.assertFalse(r.steps[0]["ok"])

    def test_page_access_follows_seo_area_and_main_site(self):
        shop = Site.objects.create(name="Joe shop", url="https://shop.joesauto.com/", client=self.joe)
        self.client.force_login(self.owner)
        self.assertRedirects(self.client.get(f"/aieo/sites/{shop.id}/"), f"/aieo/sites/{self.site.id}/", fetch_redirect_response=False)
        moe = User.objects.create_user("moe", "m@test.com", "pw-12345-long")
        areas.set_user_areas(moe, ["local"])
        self.client.force_login(moe)
        self.assertEqual(self.client.get(f"/aieo/sites/{self.site.id}/").status_code, 403)
        with mock.patch("aieo.views.run_readiness.delay") as d:
            self.client.force_login(self.owner)
            self.client.post(f"/aieo/sites/{self.site.id}/", {"do": "check"})
            d.assert_called_once_with(self.site.id)
