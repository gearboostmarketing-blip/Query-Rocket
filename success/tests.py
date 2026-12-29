from datetime import date, timedelta

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from core import areas, checklists
from core.models import Agency, AppSettings, ChecklistEntry, Client, SiteChecklist, Site

from . import health, requests_, snapshot, tasks
from .models import Care, Request, Snapshot, Touchpoint

STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


@override_settings(STORAGES=STATIC)
class SuccessTests(TestCase):
    def setUp(self):
        cache.clear()
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.joe = Client.objects.create(name="Joe's Auto", agency=gb, areas=["seo", "local", "content"])
        self.site = Site.objects.create(name="Joe's", url="https://joesauto.com/", client=self.joe)
        self.joe.main_site = self.site
        self.joe.save()
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")
        app = AppSettings.load()
        app.areas_live = ["seo", "local", "content", "success"]
        app.save()
        self.client.force_login(self.owner)

    def tasks_for(self, month, done, total, area="seo"):
        cl, _ = SiteChecklist.objects.get_or_create(site=self.site, month=month)
        for i in range(total):
            ChecklistEntry.objects.create(checklist=cl, title=f"{area} task {i}", area=area,
                                          done_at=timezone.now() if i < done else None)
        return cl

    # ---------------------------------------------------------------- health

    def test_a_client_on_track_and_in_touch_is_healthy(self):
        today = date(2027, 3, 15)
        self.tasks_for(date(2027, 3, 1), 6, 10)
        Touchpoint.objects.create(client=self.joe, summary="All good", mood="good",
                                  happened_at=timezone.make_aware(timezone.datetime(2027, 3, 10, 12)))
        h = health.for_client(self.joe, today)
        self.assertEqual(h.band, health.HEALTHY, h.reasons)
        self.assertEqual(h.expected_pct, 48)
        self.assertEqual(h.by_area, [("SEO", 6, 10)])

    def test_behind_quiet_worried_and_late_requests_add_up_to_at_risk(self):
        today = date(2027, 3, 25)
        self.tasks_for(date(2027, 3, 1), 1, 10)
        Touchpoint.objects.create(client=self.joe, summary="Unhappy about calls", mood="worried",
                                  happened_at=timezone.make_aware(timezone.datetime(2027, 1, 5, 12)))
        Request.objects.create(client=self.joe, title="Fix hours", due=date(2027, 3, 1))
        h = health.for_client(self.joe, today)
        self.assertEqual(h.band, health.RISK)
        text = " ".join(r for _, r in h.reasons)
        self.assertIn("10% done", text)
        self.assertIn("No contact in 79 days", text)
        self.assertIn("Worried", text)
        self.assertIn("1 request overdue", text)
        self.assertTrue(h.checkin_due)

    def test_notes_dont_count_as_talking_to_them(self):
        today = date(2027, 3, 15)
        Touchpoint.objects.create(client=self.joe, kind="note", summary="internal")
        h = health.for_client(self.joe, today)
        self.assertIsNone(h.days_since)
        self.assertIn("No check-in logged yet", [r for _, r in h.reasons])

    def test_planned_pieces_past_due_count(self):
        from content.models import Item
        today = date(2027, 3, 20)
        for d, status in [(3, "done"), (10, "approved"), (12, "draft"), (25, "idea")]:
            Item.objects.create(client=self.joe, kind="social", due=date(2027, 3, d), status=status, commitment="fb", slot=str(d))
        h = health.for_client(self.joe, today)
        self.assertEqual((h.delivered, h.promised), (2, 3))
        self.assertIn("1 planned piece past due", [r for _, r in h.reasons])

    def test_a_sharp_drop_in_leads_is_flagged(self):
        from data.models import Metric
        today = timezone.localdate()
        for i in range(1, 61):
            day = today - timedelta(days=i)
            Metric.objects.create(client=self.joe, date=day, source="crm", metric="leads", value=1 if i <= 30 else 3)
        h = health.for_client(self.joe, today)
        leads = next(r for r in h.results if r["metric"] == "leads")
        self.assertEqual((leads["now"], leads["before"], leads["change"]), (30, 90, -67))
        self.assertIn("Leads down 67% on the month before", [r for _, r in h.reasons])

    # ---------------------------------------------------------------- requests

    def test_requests_land_on_the_area_checklist_and_close_together(self):
        r = self.client.post(f"/success/sites/{self.site.id}/talk/", {"do": "request", "title": "New brake photos",
                                                                       "area": "content", "to_checklist": "1"}, follow=True)
        self.assertContains(r, "Added to Content and this month&#x27;s checklist.")
        req = Request.objects.get()
        self.assertEqual((req.area, req.entry.area, req.entry.title), ("content", "content", "Client asked: New brake photos"))
        ChecklistEntry.objects.filter(id=req.entry_id).update(done_at=timezone.now())
        requests_.sync(self.joe)
        req.refresh_from_db()
        self.assertEqual(req.status, Request.DONE)

    def test_a_request_for_an_area_they_dont_have_goes_to_seo(self):
        self.client.post(f"/success/sites/{self.site.id}/talk/", {"do": "request", "title": "Email blast", "area": "email"})
        self.assertEqual(Request.objects.get().area, "seo")

    def test_saying_no_needs_a_reason_and_takes_it_off_the_checklist(self):
        req = Request.objects.create(client=self.joe, title="TikTok dances", area="seo")
        requests_.route(req)
        url = f"/success/sites/{self.site.id}/talk/"
        self.client.post(url, {"do": "status", "id": req.id, "status": "declined"})
        req.refresh_from_db()
        self.assertEqual(req.status, Request.NEW)
        self.client.post(url, {"do": "status", "id": req.id, "status": "declined", "note": "Not in the plan"})
        req.refresh_from_db()
        self.assertEqual((req.status, req.note, req.entry), (Request.DECLINED, "Not in the plan", None))
        self.assertFalse(ChecklistEntry.objects.filter(title__startswith="Client asked").exists())

    # ---------------------------------------------------------------- snapshots

    def test_snapshot_shows_the_work_and_never_internal_things(self):
        cl = self.tasks_for(checklists.month_start(), 2, 4)
        Touchpoint.objects.create(client=self.joe, summary="SECRET grumbles about price", mood="worried")
        Request.objects.create(client=self.joe, title="Update hours", note="Done on the 3rd", status="done")
        r = self.client.post(f"/success/sites/{self.site.id}/snapshots/", {"do": "make", "note": "Busy month!"}, follow=True)
        snap = Snapshot.objects.get()
        self.assertNotIn(snapshot.token_of(snap), snap.token_hash)
        link = f"/s/{snapshot.token_of(snap)}/"
        self.assertContains(r, link)
        self.client.logout()
        page = self.client.get(link)
        self.assertContains(page, "Busy month!")
        self.assertContains(page, "2 of 4 tasks done")
        self.assertContains(page, "seo task 0")
        self.assertContains(page, "Update hours")
        for hidden in ("SECRET", "At risk", "Health", "invoice", "Worried"):
            self.assertNotContains(page, hidden)
        self.assertEqual(page["X-Robots-Tag"], "noindex, nofollow")
        snap.refresh_from_db()
        self.assertEqual(snap.views, 1)
        self.assertEqual(cl.entries.count(), 4)

    def test_turned_off_and_expired_links_stop_working(self):
        snap, token = snapshot.create(self.joe, self.owner)
        self.assertEqual(self.client.get(f"/s/{token}/").status_code, 200)
        self.client.post(f"/success/sites/{self.site.id}/snapshots/", {"do": "revoke", "id": snap.id})
        self.assertEqual(self.client.get(f"/s/{token}/").status_code, 404)
        snap2, token2 = snapshot.create(self.joe, self.owner)
        Snapshot.objects.filter(id=snap2.id).update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self.client.get(f"/s/{token2}/").status_code, 404)
        self.assertEqual(self.client.get("/s/guess/").status_code, 404)

    # ---------------------------------------------------------------- access, pages, digest

    def test_a_success_only_hire_sees_success_and_nothing_else(self):
        hire = User.objects.create_user("sam", "sam@test.com", "pw-12345-long")
        areas.set_user_areas(hire, ["success"])
        self.client.force_login(hire)
        self.assertEqual(self.client.get("/success/").status_code, 200)
        page = self.client.get(f"/success/sites/{self.site.id}/")
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'name="manager"', msg_prefix="only staff set who looks after a client")
        self.assertEqual(self.client.get(f"/sites/{self.site.id}/").status_code, 403)
        self.assertEqual(self.client.get(f"/content/sites/{self.site.id}/calendar/").status_code, 403)
        home = self.client.get("/")
        self.assertNotContains(home, f'href="/sites/{self.site.id}/"')
        self.assertNotContains(home, "Google rating")
        dash = self.client.get("/success/")
        self.assertContains(dash, f'href="/success/sites/{self.site.id}/"')
        self.assertNotContains(dash, 'href="/seo/"')
        tristan = User.objects.create_user("tristan", "t@test.com", "pw-12345-long")
        areas.set_user_areas(tristan, ["seo"])
        self.client.force_login(tristan)
        self.assertEqual(self.client.get("/success/").status_code, 403)

    def test_success_is_on_for_every_client_once_live_but_never_a_plan_checkbox(self):
        self.assertIn("success", areas.client_keys(self.joe))
        page = self.client.get("/clients/")
        self.assertNotContains(page, 'name="areas" value="success"')

    def test_pages_render(self):
        Touchpoint.objects.create(client=self.joe, summary="Talked", mood="good")
        Care.objects.create(client=self.joe, manager=self.owner, goals="Fill Saturdays")
        for url in ("/success/", "/success/?show=risk", "/success/?show=mine", f"/success/sites/{self.site.id}/",
                    f"/success/sites/{self.site.id}/talk/", f"/success/sites/{self.site.id}/snapshots/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.client.post(f"/success/sites/{self.site.id}/talk/", {"do": "touch", "kind": "call", "mood": "good", "summary": "Check-in",
                                                                   "on": (timezone.localdate() - timedelta(days=3)).isoformat()})
        t = Touchpoint.objects.filter(summary="Check-in").get()
        self.assertEqual(timezone.localtime(t.happened_at).date(), timezone.localdate() - timedelta(days=3))
        self.client.post(f"/success/sites/{self.site.id}/", {"do": "care", "manager": self.owner.id, "checkin_days": "3", "goals": "x"})
        self.assertEqual(Care.objects.get(client=self.joe).checkin_days, 7)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_morning_digest_goes_to_whoever_looks_after_the_client(self):
        sam = User.objects.create_user("sam", "sam@test.com", "pw-12345-long")
        areas.set_user_areas(sam, ["success"])
        Care.objects.create(client=self.joe, manager=sam)
        lines = tasks.digest()
        self.assertEqual(list(lines), [sam])
        self.assertIn("check-in due (none logged yet)", lines[sam][0])
        Touchpoint.objects.create(client=self.joe, summary="Fine", mood="good")
        self.assertEqual(tasks.digest(), {})
