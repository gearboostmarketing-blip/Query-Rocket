from datetime import date, timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from core import areas, checklists, plans
from core.crypto import encrypt
from core.models import Agency, AppSettings, ChecklistEntry, Client, Site, SiteConnector

from . import md, slots
from .models import Item, Meeting
from .views import meeting_dates

STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


@override_settings(STORAGES=STATIC)
class ContentTests(TestCase):
    def setUp(self):
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.joe = Client.objects.create(name="Joe's Auto", agency=gb, areas=["seo", "local", "content", "social"])
        self.site = Site.objects.create(name="Joe's", url="https://joesauto.com/", client=self.joe)
        self.joe.main_site = self.site
        self.joe.save()
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long", first_name="Jared")
        self.tristan = User.objects.create_user("tristan", "t@test.com", "pw-12345-long", first_name="Tristan")
        plan = plans.plan_for(self.joe)
        plan.commitments = plans.clean_commitments([
            {"area": "social", "what": "Facebook posts", "count": 3, "per": "week", "who": self.tristan.id},
            {"area": "content", "what": "Blog posts", "count": 2, "per": "month"},
            {"area": "local", "what": "Google Business Profile posts", "count": 1, "per": "week"},
            {"area": "content", "what": "Content planning meeting", "count": 1, "per": "month"},
            {"area": "local", "what": "Review replies", "count": 10, "per": "month"},
        ])
        plan.save()
        app = AppSettings.load()
        app.areas_live = ["seo", "local", "content"]
        app.save()
        self.client.force_login(self.owner)

    def test_commitments_become_slots_once(self):
        month = date(2027, 3, 1)
        made = slots.sync_client(self.joe, [month])
        fb = Item.objects.filter(kind="social", platform="facebook")
        self.assertEqual(fb.count(), 3 * 4 + 2)  # March 2027: 4 full weeks, then Mon 29 and Wed 31 (Fri is April)
        self.assertTrue(all(i.assignee_id == self.tristan.id for i in fb))
        self.assertEqual(Item.objects.filter(kind="blog").count(), 2)
        self.assertEqual(Item.objects.filter(kind="gbp").count(), 5)
        self.assertFalse(Item.objects.filter(title__icontains="meeting").exists(), "meetings aren't content")
        self.assertFalse(Item.objects.filter(title__icontains="review").exists(), "review replies are checklist work")
        self.assertEqual(slots.sync_client(self.joe, [month]), 0)
        self.assertEqual(made, Item.objects.count())

    def test_shrinking_a_commitment_removes_unstarted_future_slots(self):
        month = (timezone.localdate().replace(day=1) + timedelta(days=40)).replace(day=1)
        slots.sync_client(self.joe, [month])
        started = Item.objects.filter(kind="blog").first()
        started.body = "Half written"
        started.save()
        plan = plans.plan_for(self.joe)
        plan.commitments = [c for c in plan.commitments if c["what"] != "Blog posts"]
        plan.save()
        slots.sync_client(self.joe, [month])
        self.assertEqual(list(Item.objects.filter(kind="blog")), [started], "work already started is kept")

    def test_finishing_every_slot_ticks_the_plan_task(self):
        month = timezone.localdate().replace(day=1)
        checklists.for_month(self.site)
        slots.sync_client(self.joe, [month])
        blogs = list(Item.objects.filter(kind="blog"))
        blog_c = blogs[0].commitment
        entry = ChecklistEntry.objects.get(plan_key=blog_c)
        for b in blogs:
            self.client.post(f"/content/items/{b.id}/", {"status": "approved", "body": "Done", "title": "T"})
        entry.refresh_from_db()
        self.assertIsNotNone(entry.done_at)

    def test_calendar_shows_slots_meetings_and_moves(self):
        Meeting.objects.create(client=self.joe, title="Monthly content planning",
                               first=timezone.make_aware(timezone.datetime(2027, 1, 5, 10, 0)), repeat="monthly")
        r = self.client.get(f"/content/sites/{self.site.id}/calendar/?m=2027-3")
        self.assertContains(r, "Monthly content planning")
        self.assertNotContains(r, "Facebook posts")  # social posts are planned in Post Rocket
        self.assertContains(self.client.get(f"/social/sites/{self.site.id}/calendar/?m=2027-3"), "Facebook posts")
        it = Item.objects.filter(kind="blog").first()
        r = self.client.post(f"/content/items/{it.id}/move/", {"due": "2027-03-20"})
        it.refresh_from_db()
        self.assertEqual(it.due, date(2027, 3, 20))
        self.assertContains(self.client.get("/content/calendar/?m=2027-3"), "Joe&#x27;s Auto")

    def test_monthly_meetings_keep_their_weekday(self):
        m = Meeting(client=self.joe, first=timezone.make_aware(timezone.datetime(2027, 1, 5, 10, 0)), repeat="monthly")  # 1st Tuesday
        ds = meeting_dates(m, date(2027, 1, 1), date(2027, 4, 30))
        self.assertEqual([d.date() for d in ds], [date(2027, 1, 5), date(2027, 2, 2), date(2027, 3, 2), date(2027, 4, 6)])
        w = Meeting(client=self.joe, first=timezone.make_aware(timezone.datetime(2027, 1, 4, 9, 0)), repeat="biweekly")
        self.assertEqual([d.date() for d in meeting_dates(w, date(2027, 1, 1), date(2027, 2, 1))], [date(2027, 1, 4), date(2027, 1, 18), date(2027, 2, 1)])

    def test_ai_draft_wordpress_draft_and_pdf(self):
        it = Item.objects.create(client=self.joe, kind="blog", due=timezone.localdate(), template="cost_guide", title="Brake cost")
        with override_settings(ANTHROPIC_API_KEY="k"), mock.patch("core.ai._call_tool", return_value={"title": "How much do brakes cost?", "body": "## The short answer\nAbout $300 [ADD: local range]."}):
            self.client.post(f"/content/items/{it.id}/", {"do": "draft"})
        it.refresh_from_db()
        self.assertEqual((it.status, it.title), ("draft", "Brake cost"))
        self.assertEqual(it.body_format, "html")
        self.assertIn("<h2>The short answer</h2>", it.body)
        SiteConnector.objects.create(site=self.site, secret_enc=encrypt("s"), plugin_version="1.5.0", last_ok_at=timezone.now())
        with mock.patch("core.connector.call", return_value={"post_id": 77, "edit_url": "https://joesauto.com/wp-admin/post.php?post=77&action=edit"}) as call:
            self.client.post(f"/content/items/{it.id}/", {"do": "wordpress"})
        payload = call.call_args[0][3]
        self.assertIn("<h2>The short answer</h2>", payload["html"])
        it.refresh_from_db()
        self.assertEqual(it.wp_post_id, 77)
        mag = Item.objects.create(client=self.joe, kind="magnet", due=timezone.localdate(), title="Winter checklist", body="## Before snow\n- [ ] Tires")
        self.client.post(f"/content/items/{mag.id}/", {"do": "pdf"})
        mag.refresh_from_db()
        self.client.logout()
        self.assertEqual(self.client.get(f"/p/m/{mag.pdf_token}.pdf").status_code, 404, "not approved yet")
        mag.status = "approved"
        mag.save()
        r = self.client.get(f"/p/m/{mag.pdf_token}.pdf")
        self.assertEqual((r.status_code, r["Content-Type"], r.content[:5]), (200, "application/pdf", b"%PDF-"))

    def test_weekly_reminders(self):
        from .tasks import weekly_reminders
        Item.objects.create(client=self.joe, kind="blog", due=timezone.localdate() - timedelta(days=2), assignee=self.tristan, title="Late one")
        Item.objects.create(client=self.joe, kind="social", due=timezone.localdate() + timedelta(days=2), assignee=self.tristan, title="Soon one")
        m = Meeting.objects.create(client=self.joe, title="Planning", first=timezone.now() + timedelta(days=1), repeat="monthly")
        m.attendees.add(self.tristan)
        with override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
            weekly_reminders()
        body = next(x.body for x in mail.outbox if x.to == ["t@test.com"])
        self.assertIn("Late:", body)
        self.assertIn("Late one", body)
        self.assertIn("Planning", body)

    def test_markdown_is_safe(self):
        self.assertEqual(md.to_html("<script>alert(1)</script>"), "<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>")
        self.assertIn('<a href="https://x.com">x</a>', md.to_html("[x](https://x.com)"))
        self.assertNotIn("<a", md.to_html("[x](javascript:alert(1))"))

    def test_content_area_access(self):
        areas.set_user_areas(self.tristan, ["seo"])
        self.client.force_login(self.tristan)
        self.assertEqual(self.client.get(f"/content/sites/{self.site.id}/calendar/").status_code, 403)
