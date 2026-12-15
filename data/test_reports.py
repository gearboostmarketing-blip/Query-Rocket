from datetime import date
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings

from core.models import Agency, AppSettings, Client, ClientAccess, Site

from . import report
from .models import Metric, Report

STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


@override_settings(STORAGES=STATIC, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class ClientReportTests(TestCase):
    def setUp(self):
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.joe = Client.objects.create(name="Joe's Auto", agency=gb, areas=["seo", "data", "crm"])
        self.site = Site.objects.create(name="Joe's", url="https://joesauto.com/", client=self.joe)
        self.joe.main_site = self.site
        self.joe.save()
        app = AppSettings.load()
        app.areas_live = ["seo", "data", "crm"]
        app.save()
        for day, visitors, leads in ((date(2026, 10, 5), 300, 4), (date(2026, 11, 5), 450, 6)):
            Metric.objects.create(client=self.joe, date=day, source="web", metric="visitors", dim="", value=visitors)
            Metric.objects.create(client=self.joe, date=day, source="crm", metric="leads", dim="", value=leads)
            Metric.objects.create(client=self.joe, date=day, source="crm", metric="won_value_cents", dim="", value=leads * 50000)
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")
        self.client.force_login(self.owner)

    def test_numbers_compare_with_the_month_before(self):
        d = report.build(self.joe, date(2026, 11, 1))
        visitors = next(n for n in d["numbers"] if n["key"] == "web:visitors")
        self.assertEqual((visitors["now"], visitors["before"], visitors["change"]), (450, 300, 50))
        won = next(n for n in d["numbers"] if n["key"] == "crm:won_value_cents")
        self.assertTrue(won["money"])

    def test_drafts_are_made_on_the_day_but_never_sent(self):
        s = report.settings_for(self.joe)
        s.recipients, s.draft_day = "joe@joesauto.com", 3
        s.save()
        self.assertEqual(report.due_drafts(date(2026, 12, 2)), [])
        made = report.due_drafts(date(2026, 12, 3))
        self.assertEqual([r.month for r in made], [date(2026, 11, 1)])
        self.assertEqual(report.due_drafts(date(2026, 12, 3)), [])  # once
        self.assertEqual(made[0].status, Report.DRAFT)
        self.assertEqual(len(mail.outbox), 0)

    def test_choose_sections_review_and_send(self):
        url = f"/data/sites/{self.site.id}/reports/"
        self.client.post(url, {"do": "settings", "sections": ["numbers", "work"], "numbers": ["web:visitors", "bogus:x"],
                               "recipients": "joe@joesauto.com; nope", "draft_day": "5"})
        s = report.settings_for(self.joe)
        self.assertEqual((s.sections, s.numbers, s.recipients, s.draft_day), (["numbers", "work"], ["web:visitors"], "joe@joesauto.com", 5))
        r = self.client.post(url, {"do": "make", "month": "2026-11"})
        rep = Report.objects.get()
        page = self.client.get(r["Location"])
        self.assertContains(page, "Website visitors")
        self.assertNotContains(page, "Where results came from")
        self.client.post(r["Location"], {"do": "send", "note": "Busy month: more visitors than ever."})
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["joe@joesauto.com"])
        self.assertIn(f"/r/{rep.token}/", mail.outbox[0].body)
        rep.refresh_from_db()
        self.assertEqual(rep.status, Report.SENT)
        self.client.post(r["Location"], {"do": "send"})
        self.assertEqual(len(mail.outbox), 1)  # never twice
        self.client.logout()
        pub = self.client.get(f"/r/{rep.token}/")
        self.assertContains(pub, "Busy month")
        self.assertEqual(self.client.get("/r/not-a-real-token/").status_code, 404)

    def test_drafts_are_not_public_and_the_client_sees_sent_reports(self):
        rep = report.make(self.joe, date(2026, 11, 1))
        self.client.logout()
        self.assertEqual(self.client.get(f"/r/{rep.token}/").status_code, 404)
        u = User.objects.create_user("joe", "joe@joesauto.com", "pw-12345-long")
        ClientAccess.objects.create(user=u, client=self.joe)
        self.client.force_login(u)
        self.assertNotContains(self.client.get("/my/"), "Monthly reports")
        Report.objects.filter(id=rep.id).update(status=Report.SENT)
        self.assertContains(self.client.get("/my/"), "Monthly reports")
        self.assertEqual(self.client.get(f"/r/{rep.token}/").status_code, 200)
        self.assertEqual(self.client.get(f"/data/sites/{self.site.id}/reports/").status_code, 302)
