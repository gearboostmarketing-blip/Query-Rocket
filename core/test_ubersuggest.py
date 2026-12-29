"""Ubersuggest, with its server played by a fake that answers in the shapes the real one sent on Dec 29, 2026."""
import json
from datetime import date, timedelta
from urllib.parse import parse_qs, parse_qsl, urlparse

import httpx
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from core import ubersuggest
from core.crypto import decrypt, encrypt
from core.models import KeywordPosition, Site, TrackedKeyword, UbersuggestAccount, UbersuggestLink
from core.tasks_keywords import match_projects, sync_due
from core.tests import Base


def kw(name, new=None, old=None, status="ok", volume=880, known=True):
    pos = lambda p, d: {"position": p, "date": d, "url": "https://joesauto.test/brakes/" if p else None} if known else None  # noqa: E731
    return {"keyword": name, "language": "en", "loc_id": 2840, "sd": 23, "volume": volume, "status": status,
            "old_position": pos(old, "2026-12-10"), "new_position": pos(new, "2026-12-24"), "last_checked_on": "2026-12-24"}


class FakeUbersuggest:
    def __init__(self):
        self.good, self.refreshes, self.calls, self.stream, self.refresh_ok = "token-1", 0, [], False, True
        self.keywords = [kw("brake repair", 3, 7), kw("oil change", None, None), kw("tire shop", status="unstable", known=False),
                         kw("engine repair", 40, None), kw("car ac", None, 12, volume=None)]
        self.ai_works = True

    def __call__(self, req):
        path = req.url.path
        if path == "/register":
            self.registered = json.loads(req.content)
            return httpx.Response(201, json={"client_id": "qr-client"})
        if path == "/token":
            form = dict(parse_qsl(req.content.decode()))
            self.form = form
            if form["grant_type"] == "refresh_token":
                if not self.refresh_ok:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                self.refreshes += 1
                self.good = f"token-r{self.refreshes}"
            return httpx.Response(200, json={"access_token": self.good, "refresh_token": f"refresh-{self.refreshes}", "expires_in": 3600})
        if req.headers["authorization"] != f"Bearer {self.good}":
            return httpx.Response(401)
        msg = json.loads(req.content)
        if msg["method"] == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2025-06-18"}},
                                  headers={"Mcp-Session-Id": "s1"})
        assert req.headers["mcp-session-id"] == "s1"
        if msg["method"] == "notifications/initialized":
            return httpx.Response(202)
        name, args = msg["params"]["name"], msg["params"]["arguments"]
        self.calls.append((name, args))
        text, bad = self.tool(name)
        body = {"jsonrpc": "2.0", "id": msg["id"], "result": {"content": [{"type": "text", "text": text}], "isError": bad}}
        if self.stream:
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  text=f': hi\n\nevent: message\ndata: {{"jsonrpc":"2.0","method":"notifications/progress"}}\n\nevent: message\ndata: {json.dumps(body)}\n\n')
        return httpx.Response(200, json=body)

    def tool(self, name):
        if name == "list_projects":
            return json.dumps({"projects": [
                {"id": "p1", "domain": "www.joesauto.test", "subpath": None, "title": "Joe&#039;s", "has_brand": True, "keywords": {"a": []},
                 "locations": [{"lang": "en", "loc_id": 2840}]},
                {"id": "p2", "domain": "other.test", "title": "Other", "has_brand": False, "keywords": {}, "locations": [{"lang": "en", "loc_id": 2840}]}]}), False
        if name == "project_position_info":
            return json.dumps({"keywords": self.keywords, "done": True, "next_update": "2099-01-01"}), False
        if name == "brand_visibility_overview":
            if not self.ai_works:
                return "report failed", True
            return "pending_update: still computing\n" + json.dumps({
                "overview": {"user_brand_visibility_percentage": {"current": 12.34}, "user_brand_total_mentions": 5, "total_answers": 157,
                             "total_prompts": 20, "last_cycle": {"date": "2026-12-24"},
                             "user_brand_by_provider": [{"provider": "openai", "visibility_percentage": {"current": 20}}]},
                "brand_aggregations": [{"brand": "Rival", "visibility": 36.31, "is_user_brand": False}, {"brand": "Joe", "visibility": 50, "is_user_brand": True}]}), False
        return json.dumps({"searched_keywords": [{"keyword": "brakes", "volume": 1000, "sd": 40, "cpcDollars": 5.5}],
                           "results": [{"keyword": "Brake repair", "volume": 880, "sd": 20, "cpcDollars": 9}, {"keyword": "brakes", "volume": 1}]}), False


@override_settings(DOMAIN="hub.test")
class UbersuggestTests(Base):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.fake = FakeUbersuggest()
        ubersuggest.TRANSPORT = httpx.MockTransport(self.fake)
        self.addCleanup(setattr, ubersuggest, "TRANSPORT", None)
        self.boss = User.objects.create_user("boss2", password="x", is_staff=True, is_superuser=True)
        self.client.force_login(self.boss)

    def connect(self, **kw):
        return UbersuggestAccount.objects.create(**{
            "client_id": "qr-client", "access_token_enc": encrypt("token-1"), "refresh_token_enc": encrypt("refresh-0"),
            "access_expires_at": timezone.now() + timedelta(hours=1), "connected_at": timezone.now(), **kw})

    def test_signing_in_links_sites_and_reads_rankings(self):
        r = self.client.post("/ubersuggest/connect/")
        q = parse_qs(urlparse(r["Location"]).query)
        self.assertTrue(r["Location"].startswith(ubersuggest.HOST + "/authorize?"))
        self.assertEqual((q["code_challenge_method"], q["redirect_uri"]), (["S256"], ["https://hub.test/ubersuggest/callback/"]))
        self.assertNotIn("content", self.fake.registered["scope"])  # never ask for more than reading needs
        self.client.get("/ubersuggest/callback/", {"code": "c", "state": q["state"][0]})
        self.assertTrue(self.fake.form["code_verifier"])
        acct = ubersuggest.account()
        self.assertEqual(decrypt(acct.access_token_enc), "token-1")
        self.assertNotIn("token-1", acct.access_token_enc)
        self.assertEqual(UbersuggestLink.objects.get().site, self.site)
        page = self.client.get(f"/sites/{self.site.id}/keywords/")
        self.assertContains(page, "brake repair")
        self.assertContains(page, "Up 4")
        self.assertContains(page, "Was 12")
        self.assertContains(page, "12.3%")
        self.assertNotContains(page, ">None<")
        self.assertContains(self.client.get("/ubersuggest/"), "joesauto.test")

    def test_a_forged_return_is_refused(self):
        self.client.post("/ubersuggest/connect/")
        self.client.get("/ubersuggest/callback/", {"code": "c", "state": "wrong"})
        self.assertIsNone(ubersuggest.account())

    def test_not_ranking_and_not_settled_are_different(self):
        self.connect()
        match_projects()
        states = dict(TrackedKeyword.objects.values_list("keyword", "state"))
        self.assertEqual(states, {"brake repair": "ranked", "oil change": "none", "tire shop": "unsettled", "engine repair": "ranked", "car ac": "none"})
        self.assertFalse(KeywordPosition.objects.filter(keyword__keyword="tire shop").exists())
        self.assertEqual(list(KeywordPosition.objects.filter(keyword__keyword="brake repair").order_by("date").values_list("position", flat=True)), [7, 3])
        match_projects()
        self.assertEqual(KeywordPosition.objects.filter(keyword__keyword="brake repair").count(), 2)

    def test_streamed_answers_work_too(self):
        self.connect()
        self.fake.stream = True
        match_projects()
        self.assertEqual(TrackedKeyword.objects.count(), 5)

    def test_a_refused_token_is_renewed_once_and_the_new_refresh_token_kept(self):
        self.connect()
        self.fake.good = "changed-on-their-side"
        self.assertTrue(ubersuggest.call("list_projects")["projects"])
        self.assertEqual((self.fake.refreshes, decrypt(ubersuggest.account().refresh_token_enc)), (1, "refresh-1"))

    def test_an_ended_sign_in_stops_asking_and_says_so_but_keeps_the_numbers(self):
        self.connect()
        match_projects()
        UbersuggestAccount.objects.update(access_expires_at=timezone.now() - timedelta(hours=1))
        UbersuggestLink.objects.update(next_update=date.today())
        self.fake.refresh_ok = False
        sync_due()
        self.assertTrue(ubersuggest.account().signed_out)
        self.assertEqual(sync_due(), 0)
        page = self.client.get(f"/sites/{self.site.id}/keywords/")
        self.assertContains(page, "signed out")
        self.assertContains(page, "brake repair")

    def test_a_failed_ai_report_doesnt_lose_the_rankings(self):
        self.connect()
        self.fake.ai_works = False
        match_projects()
        link = UbersuggestLink.objects.get()
        self.assertEqual(TrackedKeyword.objects.count(), 5)
        self.assertIn("Rankings are up to date", link.last_error)

    def test_a_site_is_only_read_again_when_new_numbers_are_due(self):
        self.connect()
        match_projects()
        self.fake.calls.clear()
        self.assertEqual(sync_due(), 0)
        self.assertEqual([c[0] for c in self.fake.calls], ["list_projects"])

    def test_keywords_removed_in_ubersuggest_go_away(self):
        self.connect()
        match_projects()
        self.fake.keywords = self.fake.keywords[:1]
        match_projects()
        self.assertEqual(TrackedKeyword.objects.count(), 1)

    def test_changing_project_never_mixes_two_sites_numbers(self):
        self.connect()
        match_projects()
        self.fake.keywords = [kw("something else", 5, 5)]
        self.client.post(f"/sites/{self.site.id}/keywords/project/", {"project": "p2"})
        self.assertEqual(list(TrackedKeyword.objects.values_list("keyword", flat=True)), ["something else"])
        self.client.post(f"/sites/{self.site.id}/keywords/project/", {"project": "nope"})
        self.assertEqual(UbersuggestLink.objects.get().project_id, "p2")

    def test_ideas_are_searched_once_a_day_and_marked_when_tracked(self):
        self.connect()
        match_projects()
        self.fake.calls.clear()
        for _ in range(2):
            page = self.client.post(f"/sites/{self.site.id}/keywords/", {"phrase": "brakes"})
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual([(r["keyword"], r["tracked"]) for r in page.context["found"]], [("brakes", False), ("Brake repair", True)])

    def test_only_reading_tools_can_be_called(self):
        self.connect()
        with self.assertRaises(ValueError):
            ubersuggest.call("create_project")

    def test_team_members_cant_connect_or_disconnect(self):
        self.connect()
        self.client.force_login(User.objects.create_user("writer", password="x"))
        self.assertNotContains(self.client.get("/ubersuggest/"), "Disconnect")
        for path in ("connect", "disconnect", "refresh"):
            self.client.post(f"/ubersuggest/{path}/")
        self.client.post(f"/sites/{self.site.id}/keywords/project/", {"project": "p1"})
        self.assertIsNotNone(ubersuggest.account())
        self.assertFalse(UbersuggestLink.objects.exists())

    def test_the_page_opens_in_every_state(self):
        url = f"/sites/{self.site.id}/keywords/"
        self.assertEqual(self.client.get(url).status_code, 200)
        self.connect(projects=[{"id": "p2", "domain": "other.test", "keywords": 0, "locations": [], "brand": False}])
        self.assertContains(self.client.get(url), "Pick the Ubersuggest project")
        self.assertEqual(self.client.get("/ubersuggest/").status_code, 200)
        self.assertEqual(Site.objects.count(), 1)
