import json
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import Agency, AppSettings, Client, Site
from data.ingest import find_or_create_person

from . import doc as D, events, hooks, render, sending, ses
from .models import (Automation, AutomationStep, Brand, Campaign, Click, Design, Enrollment, SavedSection, SavedTemplate, Send,
                     SendingDomain, Settings, Subscription)

STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


class FakeSES:
    def __init__(self, fail=None):
        self.sent, self.fail = [], fail or []

    def send_email(self, **kw):
        if self.fail:
            raise self.fail.pop(0)
        self.sent.append(kw)
        return {"MessageId": f"m{len(self.sent)}"}


class Throttling(Exception):
    pass


class MessageRejected(Exception):
    pass


def doc(*blocks, layout="1"):
    return {"rows": [{"layout": layout, "cols": [{"blocks": list(blocks)}] if layout == "1" else [{"blocks": [b]} for b in blocks]}]}


@override_settings(STORAGES=STATIC, AWS_ACCESS_KEY_ID="AKIA", AWS_SECRET_ACCESS_KEY="s", DOMAIN="hub.test", SES_RATE=0)
class BuilderTests(TestCase):
    def setUp(self):
        self.ses = FakeSES()
        ses._client = self.ses
        render._cache.clear()
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.gcm = Client.objects.create(name="God's Country Maples", agency=gb, areas=["seo", "data", "crm", "email"])
        self.site = Site.objects.create(name="GCM", url="https://godscountrymaples.com/", client=self.gcm)
        self.gcm.main_site = self.site
        self.gcm.save()
        Settings.objects.create(client=self.gcm, postal_address="10337 Route 104, Middleburg, PA")
        self.dom = SendingDomain.objects.create(client=self.gcm, domain="mail.godscountrymaples.com", status="verified", from_name="GCM")
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long", first_name="Jared")
        app = AppSettings.load()
        app.areas_live = ["seo", "local", "data", "crm", "email"]
        app.save()
        self.client.force_login(self.owner)

    def tearDown(self):
        ses._client = None

    def person(self, email, name="", tags=None):
        p = find_or_create_person(self.gcm, email=email, name=name)
        sending.subscribe(p, "test", tags=tags)
        return p

    def campaign(self, d=None, **kw):
        des = Design.objects.create(subject="Syrup season, {{first_name|friend}}", doc=D.clean(d or doc({"type": "text", "html": "<p>Hi {{first_name|there}}</p>"})))
        return Campaign.objects.create(client=self.gcm, name="Dec", design=des, domain=self.dom, **kw)

    # ---------------------------------------------------------------- the document

    def test_clean_keeps_only_safe_things(self):
        d = D.clean({"style": {"bg": "red", "link": "#123456", "font": "comic"}, "rows": [{"layout": "9", "cols": [{"blocks": [
            {"type": "text", "html": '<p onclick="x">Hi <script>bad()</script><a href="javascript:alert(1)">j</a> <a href="https://ok.test">ok</a></p><img src=x>'},
            {"type": "button", "label": "Go", "url": "javascript:alert(1)"},
            {"type": "image", "src": "data:image/png;base64,AAA", "width": 900},
            {"type": "evil"}]}]}]})
        b = list(D.blocks(d))
        self.assertEqual([x["type"] for x in b], ["text", "button", "image"])
        self.assertNotIn("script", b[0]["html"])
        self.assertNotIn("onclick", b[0]["html"])
        self.assertNotIn("javascript", b[0]["html"])
        self.assertIn('href="https://ok.test"', b[0]["html"])
        self.assertEqual((b[1]["url"], b[2]["src"], b[2]["width"]), ("", "", 100))
        self.assertEqual((d["style"]["bg"], d["style"]["link"], d["style"]["font"], d["rows"][0]["layout"]), ("#f4f4f2", "#123456", "helvetica", "1"))

    def test_changing_columns_never_loses_blocks(self):
        d = D.clean({"rows": [{"layout": "1", "cols": [{"blocks": [{"type": "text", "html": "a"}]}, {"blocks": [{"type": "text", "html": "b"}]}]}]})
        self.assertEqual(len(list(D.blocks(d))), 2)

    def test_older_designs_convert(self):
        d = D.from_legacy([{"type": "heading", "text": "Hi"}, {"type": "text", "text": "**Bold** [shop](https://s.test)"},
                           {"type": "columns", "left": "L", "right": "R"}, {"type": "button", "label": "Go", "url": "https://g.test"}])
        self.assertEqual([r["layout"] for r in d["rows"]], ["1", "1", "1-1", "1"])
        self.assertIn('<strong>Bold</strong> <a href="https://s.test">shop</a>', list(D.blocks(d))[1]["html"])

    # ---------------------------------------------------------------- rendering

    def test_render_columns_video_social_and_hidden_on_phones(self):
        d = D.clean({"rows": [
            {"layout": "1-1", "hide_mobile": True, "cols": [{"blocks": [{"type": "text", "html": "<p>Left</p>"}]}, {"blocks": [{"type": "text", "html": "<p>Right</p>"}]}]},
            {"layout": "1", "cols": [{"blocks": [{"type": "video", "url": "https://youtu.be/dQw4w9WgXcQ", "alt": "Tour"},
                                                  {"type": "social", "links": [{"net": "facebook", "url": "https://facebook.com/gcm"}]},
                                                  {"type": "image", "src": ""}, {"type": "button", "label": "X", "url": ""}]}]}]})
        des = Design(subject="S", preheader="P", doc=d)
        subject, html, text = render.render(des, {}, "GCM", "Route 104", "https://hub.test/e/u/x/")
        self.assertIn("qr-hide-mobile", html)
        self.assertIn("img.youtube.com/vi/dQw4w9WgXcQ/hqdefault.jpg", html)
        self.assertIn("https://facebook.com/gcm", html)
        self.assertIn("https://hub.test/e/u/x/", html)
        self.assertIn("Route 104", html)
        self.assertIn("Facebook: https://facebook.com/gcm", text)
        self.assertIn("Unsubscribe: https://hub.test/e/u/x/", text)

    def test_names_are_escaped_and_mjml_runs_once_per_campaign(self):
        for i in range(5):
            self.person(f"p{i}@example.com", name="<b>Eve</b>" if i == 0 else f"Pat{i}")
        c = self.campaign()
        with mock.patch("mailrocket.render.mjml_to_html", wraps=render.mjml_to_html) as mj:
            n, _ = sending.send_campaign(c, "https://hub.test")
        self.assertEqual((n, mj.call_count), (5, 1))
        bodies = [m["Content"]["Simple"]["Body"]["Html"]["Data"] for m in self.ses.sent]
        self.assertTrue(any("&lt;b&gt;Eve&lt;/b&gt;" in b for b in bodies))
        self.assertFalse(any("<b>Eve</b>" in b for b in bodies))
        self.assertEqual(len({m["Content"]["Simple"]["Headers"][0]["Value"] for m in self.ses.sent}), 5, "each person has their own unsubscribe link")

    # ---------------------------------------------------------------- reliable sending

    def test_temporary_failures_are_retried_permanent_ones_are_not(self):
        a, b = self.person("a@example.com"), self.person("b@example.com")
        self.ses.fail = [Throttling("Throttling: Maximum sending rate exceeded"), MessageRejected("MessageRejected: bad address")]
        c = self.campaign()
        n, _ = sending.send_campaign(c, "https://hub.test")
        self.assertEqual(n, 0)
        Send.objects.update(sent_at=None)  # both failed
        self.assertEqual(sending.retry_failed("https://hub.test"), 1)
        self.assertEqual(Send.objects.get(person=a).sent_at is not None, True)
        self.assertEqual(Send.objects.get(person=b).attempts, sending.MAX_ATTEMPTS)
        self.assertEqual(sending.retry_failed("https://hub.test"), 0)

    def test_a_send_interrupted_mid_way_is_never_sent_twice(self):
        p = self.person("a@example.com")
        c = self.campaign()
        Send.objects.create(client=self.gcm, person=p, campaign=c, attempts=1)  # a worker died after claiming it
        n, _ = sending.send_campaign(c, "https://hub.test")
        self.assertEqual((n, len(self.ses.sent)), (0, 0))

    def test_a_stalled_campaign_is_picked_up_again(self):
        self.person("a@example.com")
        c = self.campaign(status="sending", heartbeat_at=timezone.now() - timedelta(minutes=30))
        from .tasks import every_few_minutes
        with mock.patch("mailrocket.tasks.send_campaign_task.delay") as d:
            every_few_minutes()
        d.assert_called_once_with(c.id, "https://hub.test")

    # ---------------------------------------------------------------- A/B, audiences, resend

    def test_ab_subject_test_then_winner_to_everyone_else(self):
        for i in range(40):
            self.person(f"p{i}@example.com", name=f"P{i}")
        c = self.campaign(subject_b="Last call for syrup", ab_pct=50, ab_hours=2)
        n, why = sending.send_campaign(c, "https://hub.test")
        self.assertEqual(why, "testing")
        c.refresh_from_db()
        test = Send.objects.filter(campaign=c)
        self.assertTrue(test.filter(variant="a").exists() and test.filter(variant="b").exists())
        self.assertLess(test.count(), 40)
        test.filter(variant="b").update(opened_at=timezone.now())
        self.assertEqual(sending.send_campaign(c, "https://hub.test")[1], "testing", "waits for the test window")
        Campaign.objects.filter(id=c.id).update(ab_test_sent_at=timezone.now() - timedelta(hours=3))
        c.refresh_from_db()
        sending.send_campaign(c, "https://hub.test")
        c.refresh_from_db()
        self.assertEqual((c.ab_winner, c.status), ("b", "sent"))
        self.assertEqual(Send.objects.filter(campaign=c).count(), 40)
        rest = [m for m in self.ses.sent[test.count():]]
        self.assertTrue(all(m["Content"]["Simple"]["Subject"]["Data"] == "Last call for syrup" for m in rest))

    def test_custom_audience_rules(self):
        a = self.person("a@example.com", tags=["winter"])
        self.person("b@example.com", tags=["summer"])
        old = self.person("c@example.com", tags=["winter"])
        Subscription.objects.filter(person=old).update(consented_at=timezone.now() - timedelta(days=400))
        c = self.campaign(audience="custom", rules=[{"field": "tag", "value": "Winter"}, {"field": "subscribed_within", "value": "30"}])
        self.assertEqual([s.person_id for s in sending.audience(c)], [a.id])
        c.rules = [{"field": "nonsense", "value": 1}]
        self.assertEqual(sending.audience(c), [], "a custom audience with no valid rules sends to nobody")

    def test_resend_goes_only_to_people_who_didnt_open(self):
        a, b = self.person("a@example.com"), self.person("b@example.com")
        c = self.campaign()
        sending.send_campaign(c, "https://hub.test")
        Send.objects.filter(campaign=c, person=a).update(opened_at=timezone.now())
        r = self.client.post(f"/email/campaigns/{c.id}/resend/")
        copy = Campaign.objects.get(resend_of=c)
        self.assertEqual([s.person_id for s in sending.audience(copy)], [b.id])
        self.assertEqual(copy.status, "draft")

    def test_clicks_are_recorded_per_link(self):
        p = self.person("a@example.com")
        c = self.campaign()
        sending.send_campaign(c, "https://hub.test")
        mid = Send.objects.get(person=p).message_id
        events.apply({"eventType": "Click", "mail": {"messageId": mid}, "click": {"link": "https://shop.test/syrup"}})
        events.apply({"eventType": "Click", "mail": {"messageId": mid}, "click": {"link": "javascript:alert(1)"}})
        self.assertEqual(list(Click.objects.values_list("url", flat=True)), ["https://shop.test/syrup"])
        self.assertContains(self.client.get(f"/email/campaigns/{c.id}/"), "https://shop.test/syrup")

    def test_deleting_an_automation_email_keeps_peoples_place(self):
        a = Automation.objects.create(client=self.gcm, name="Welcome", domain=self.dom, active=True)
        steps = [AutomationStep.objects.create(automation=a, order=i, wait_days=1, design=Design.objects.create(subject=f"E{i}")) for i in range(3)]
        p = self.person("a@example.com")
        en = Enrollment.objects.create(automation=a, person=p, next_step=2, next_at=timezone.now())
        self.client.post(f"/email/automations/{a.id}/", {"step": steps[0].id, "do": "del_step"})
        en.refresh_from_db()
        self.assertEqual(en.next_step, 1)
        self.assertEqual(list(a.steps.values_list("order", flat=True)), [0, 1])
        self.assertEqual(a.steps.all()[1].design.subject, "E2")

    # ---------------------------------------------------------------- builder endpoints

    def test_save_preview_and_checks(self):
        c = self.campaign()
        url = f"/email/designs/{c.design.id}/"
        d = doc({"type": "text", "html": "<p>Hi {{first_name}}, {{shoe_size}}</p>"}, {"type": "image", "src": "https://gcm.test/a.jpg"},
                {"type": "button", "label": "Go", "url": ""})
        r = self.client.post(url + "save/", json.dumps({"doc": d, "subject": "FREE SYRUP FOR EVERYONE!!!", "version": c.design.updated_at.isoformat()}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 200)
        p = self.client.post(url + "preview/", json.dumps({}), content_type="application/json").json()
        msgs = " ".join(x["msg"] for x in p["checks"])
        for expected in ("capitals", "exclamation", "preview text", "no description", "no link", "shoe_size", "no fallback"):
            self.assertIn(expected, msgs)
        self.assertIn("Mary", p["html"])

    def test_someone_elses_newer_save_is_not_overwritten(self):
        c = self.campaign()
        old = c.design.updated_at.isoformat()
        Design.objects.filter(id=c.design.id).update(updated_by="tristan", subject="Tristan's", updated_at=timezone.now() + timedelta(seconds=5))
        r = self.client.post(f"/email/designs/{c.design.id}/save/", json.dumps({"subject": "Mine", "version": old}), content_type="application/json")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(Design.objects.get(id=c.design.id).subject, "Tristan's")

    def test_sent_email_is_locked(self):
        c = self.campaign(status="sent")
        r = self.client.post(f"/email/designs/{c.design.id}/save/", json.dumps({"subject": "x"}), content_type="application/json")
        self.assertEqual(r.status_code, 409)

    def test_templates_sections_and_brand(self):
        self.client.post(f"/email/sites/{self.site.id}/setup/", {"do": "brand", "accent": "#225588", "font": "georgia",
                                                                  "social_facebook": "https://facebook.com/gcm", "logo": "javascript:x"})
        b = Brand.objects.get(client=self.gcm)
        self.assertEqual((b.style["button"], b.style["font"], b.logo, b.social), ("#225588", "georgia", "", [{"net": "facebook", "url": "https://facebook.com/gcm"}]))
        c = self.campaign()
        url = f"/email/designs/{c.design.id}/templates/"
        listing = self.client.get(url).json()
        self.assertIn("newsletter", [s["key"] for s in listing["starters"]])
        d = self.client.post(url, json.dumps({"starter": "newsletter"}), content_type="application/json").json()["doc"]
        self.assertEqual(d["style"]["button"], "#225588")
        self.assertIn("https://facebook.com/gcm", json.dumps(d))
        self.client.post(url + "save/", json.dumps({"name": "Monthly", "shared": True}), content_type="application/json")
        self.assertIsNone(SavedTemplate.objects.get(name="Monthly").client)
        r = self.client.post(f"/email/designs/{c.design.id}/sections/save/", json.dumps({"name": "Hours", "row": d["rows"][0]}), content_type="application/json")
        self.assertEqual(SavedSection.objects.get().name, "Hours")
        page = self.client.get(f"/email/campaigns/{c.id}/")
        self.assertContains(page, "mb-config")
        self.assertContains(page, "Hours")


@override_settings(STORAGES=STATIC, AWS_ACCESS_KEY_ID="AKIA", AWS_SECRET_ACCESS_KEY="s", DOMAIN="hub.test", SES_RATE=0)
class ReportTests(BuilderTests):
    def test_report_counts_people_not_apples_robot(self):
        from . import reporting
        people = [self.person(f"p{i}@example.com", name=f"P{i}") for i in range(4)]
        c = self.campaign(doc({"type": "button", "label": "Shop", "url": "https://shop.test/syrup"}))
        sending.send_campaign(c, "https://hub.test")
        mids = {s.person_id: s.message_id for s in Send.objects.filter(campaign=c)}
        apple = "Mozilla/5.0"
        iphone = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
        events.apply({"eventType": "Open", "mail": {"messageId": mids[people[0].id]}, "open": {"userAgent": apple}})
        events.apply({"eventType": "Open", "mail": {"messageId": mids[people[1].id]}, "open": {"userAgent": "Mozilla/5.0 via ggpht.com GoogleImageProxy"}})
        events.apply({"eventType": "Open", "mail": {"messageId": mids[people[2].id]}, "open": {"userAgent": apple}})
        events.apply({"eventType": "Click", "mail": {"messageId": mids[people[2].id]}, "click": {"userAgent": iphone, "link": "https://shop.test/syrup"}})
        r = reporting.campaign(c)
        self.assertEqual((r["sent"], r["opened"], r["real"], r["clicked"]), (4, 3, 2, 1))
        self.assertEqual(r["real_open_pct"], 50.0)
        self.assertEqual(dict(r["apps"]), {"Apple Mail": 2, "Gmail": 1})
        self.assertEqual(r["links"][0]["people"], 1)
        page = self.client.get(f"/email/campaigns/{c.id}/report/")
        self.assertContains(page, "50.0%")
        self.assertContains(page, "qr-cm")
        csv_ = self.client.get(f"/email/campaigns/{c.id}/report/?show=clicked&format=csv").content.decode()
        self.assertIn("p2@example.com", csv_)
        self.assertNotIn("p0@example.com", csv_)
        self.client.post(f"/email/campaigns/{c.id}/report/", {"do": "tag", "show": "clicked", "tag": "syrup-clickers"})
        self.assertEqual(list(Subscription.objects.filter(tags__icontains="syrup-clickers").values_list("person_id", flat=True)), [people[2].id])

    def test_mail_app_detection(self):
        from .reporting import mail_app
        self.assertEqual(mail_app("Mozilla/5.0"), ("Apple Mail", "Unknown", True))
        self.assertEqual(mail_app("Microsoft Outlook 16.0")[:2], ("Outlook", "Computer"))
        self.assertEqual(mail_app("Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/120 Mobile")[1], "Phone")

    def test_subscriber_profile_and_list_growth(self):
        p = self.person("a@example.com", name="Ann")
        sub = Subscription.objects.get(person=p)
        r = self.client.post(f"/email/subscribers/{sub.id}/", {"do": "tags", "tags": "customer, Customer, winter"})
        sub.refresh_from_db()
        self.assertEqual(sub.tags, ["customer", "winter"])
        self.assertContains(self.client.get(f"/email/subscribers/{sub.id}/"), "Ann")
        from . import reporting
        self.assertEqual(reporting.list_growth(self.gcm, 3)[-1]["total"], 1)
        self.assertContains(self.client.get(f"/email/sites/{self.site.id}/"), "List over the last year")
