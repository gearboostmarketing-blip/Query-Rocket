import json
from datetime import datetime, timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import Agency, AppSettings, Client, ClientAccess, Site
from data.ingest import find_or_create_person
from data.models import Event, Person

from . import automation, booking, chat, forms_, hours, inbound, leads, notify, public
from .models import (Activity, Appointment, ChatThread, Form, FormEntry, Lead, PhoneSettings, Service, TimeOff,
                     TrackingNumber, Workflow, WorkflowRun)

STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
SETTINGS = dict(STORAGES=STATIC, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", DEFAULT_FROM_EMAIL="hub@gearboost.test",
                TWILIO_ACCOUNT_SID="AC" + "1" * 32, TWILIO_AUTH_TOKEN="t", DOMAIN="hub.gearboost.test")
ORIGIN = {"HTTP_ORIGIN": "https://joesauto.com"}


@override_settings(**SETTINGS)
class Base(TestCase):
    def setUp(self):
        from django.core.mail import get_connection
        for target, kw in (("core.conf.email_configured", {"return_value": True}), ("core.conf.mail_connection", {"side_effect": lambda: get_connection()})):
            p = mock.patch(target, **kw)
            p.start()
            self.addCleanup(p.stop)
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.joe = Client.objects.create(name="Joe's Auto", agency=gb, areas=["seo", "crm", "email", "data"])
        self.site = Site.objects.create(name="Joe's", url="https://joesauto.com/", client=self.joe)
        self.joe.main_site = self.site
        self.joe.save()
        app = AppSettings.load()
        app.areas_live = ["seo", "crm", "email", "data"]
        app.email_from = "hub@gearboost.test"
        app.save()
        from core import conf
        conf.clear()
        PhoneSettings.objects.create(client=self.joe, texting_registered=True, business_number="+15705550100")
        TrackingNumber.objects.create(client=self.joe, number="+15705550199", source="direct")
        self.w = public.widget_of(self.joe)
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")
        from .models import AlertSettings
        AlertSettings.objects.create(client=self.joe, emails=["joe@joesauto.com"])

    def post_json(self, url, data, **extra):
        return self.client.post(url, json.dumps(data), content_type="application/json", **{**ORIGIN, **extra})


class FormTests(Base):
    def test_a_form_answer_becomes_a_lead_with_its_source(self):
        f = forms_.new_form(self.joe, "quote")
        page = self.client.get(f"/w/{self.w.key}/f/{f.key}/?vid=abcdefgh123&page=https://joesauto.com/brakes/")
        self.assertContains(page, "Job address")
        self.assertIn("frame-ancestors 'self'", page["Content-Security-Policy"])
        self.assertIn("https://joesauto.com", page["Content-Security-Policy"])
        ids = {x["label"]: x["id"] for x in f.fields}
        r = self.post_json(f"/w/{self.w.key}/f/{f.key}/submit/", {"fields": {
            ids["Name"]: "Mary Smith", ids["Phone"]: "(570) 555-1234", ids["Email"]: "mary@example.com",
            ids["What do you need?"]: "Repair", ids["Tell us about the job"]: "Brakes squeal"}, "ms": 9000,
            "page": "https://joesauto.com/brakes/"})
        self.assertEqual(r.json()["ok"], True)
        self.assertEqual(r["Access-Control-Allow-Origin"], "https://joesauto.com")
        lead = Lead.objects.get()
        self.assertEqual((lead.came_by, lead.person.name), ("form", "Mary Smith"))
        self.assertIn("Brakes squeal", lead.summary)
        self.assertIn("What do you need?: Repair", lead.summary)
        self.assertTrue(Event.objects.filter(kind=Event.FORM, person=lead.person, path="/brakes/").exists())
        self.assertEqual(FormEntry.objects.get().lead, lead)

    def test_required_fields_and_contact_details(self):
        f = forms_.new_form(self.joe, "contact")
        r = self.post_json(f"/w/{self.w.key}/f/{f.key}/submit/", {"fields": {}, "ms": 9000})
        self.assertEqual(r.status_code, 400)
        self.assertTrue(r.json()["errors"])
        self.assertFalse(Lead.objects.exists())

    def test_bots_are_kept_out(self):
        f = forms_.new_form(self.joe, "callback")
        ids = {x["label"]: x["id"] for x in f.fields}
        self.post_json(f"/w/{self.w.key}/f/{f.key}/submit/", {"fields": {ids["Name"]: "Bot", ids["Best number"]: "5705551111"},
                                                                 "website_url": "http://spam.example", "ms": 9000})
        self.post_json(f"/w/{self.w.key}/f/{f.key}/submit/", {"fields": {ids["Name"]: "Fast", ids["Best number"]: "5705551112"}, "ms": 200})
        self.assertEqual(FormEntry.objects.filter(spam=True).count(), 2)
        self.assertFalse(Lead.objects.exists())

    def test_other_websites_cant_post(self):
        f = forms_.new_form(self.joe, "callback")
        r = self.client.post(f"/w/{self.w.key}/f/{f.key}/submit/", "{}", content_type="application/json", HTTP_ORIGIN="https://evil.example")
        self.assertEqual(r.status_code, 429)
        self.assertNotIn("Access-Control-Allow-Origin", r)

    def test_ticking_the_box_joins_the_email_list(self):
        from mailrocket.models import Subscription
        f = forms_.new_form(self.joe, "contact")
        f.optin_label, f.optin_tag = "Send me tips", "quote-form"
        f.save()
        ids = {x["label"]: x["id"] for x in f.fields}
        data = {"fields": {ids["Name"]: "Ann", ids["Phone"]: "5705552222", ids["Email"]: "ann@example.com", ids["How can we help?"]: "Hi"}, "ms": 5000}
        self.post_json(f"/w/{self.w.key}/f/{f.key}/submit/", data)
        self.assertFalse(Subscription.objects.exists())
        data["fields"][ids["Email"]] = "bea@example.com"
        data["fields"][ids["Phone"]] = "5705553333"
        self.post_json(f"/w/{self.w.key}/f/{f.key}/submit/", {**data, "optin": 1})
        sub = Subscription.objects.get()
        self.assertEqual((sub.person.email, sub.tags), ("bea@example.com", ["quote-form"]))

    def test_builder_saves_fields(self):
        f = forms_.new_form(self.joe, "contact")
        self.client.force_login(self.owner)
        fields = [{"type": "text", "label": "Your name", "role": "name", "required": True}, {"type": "email", "label": "Email", "required": True},
                  {"type": "radio", "label": "Size", "options": "Small\nLarge"}]
        r = self.client.post(f"/crm/forms/{f.id}/", {"fields_json": json.dumps(fields), "name": "Sizes", "active": "1"}, HTTP_X_REQUESTED_WITH="fetch")
        self.assertEqual([x["id"] for x in r.json()["fields"]], ["your-name", "email", "size"])
        f.refresh_from_db()
        self.assertEqual(f.fields[2]["options"], ["Small", "Large"])
        self.assertEqual(self.client.get(f"/crm/forms/{f.id}/entries/?format=csv").status_code, 200)


class ChatTests(Base):
    def setUp(self):
        super().setUp()
        self.w.chat_on = True
        self.w.save()

    def test_a_chat_reaches_the_team_and_back(self):
        with self.captureOnCommitCallbacks(execute=True):
            r = self.post_json(f"/w/{self.w.key}/chat/start/", {"body": "Do you do brakes on Saturdays?", "page": "https://joesauto.com/"})
        tok = r.json()["token"]
        t = ChatThread.objects.get()
        self.assertEqual(len(mail.outbox), 1)  # the team hears about it
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(f"/crm/sites/{self.site.id}/inbox/"), "Visitor")
        self.client.post(f"/crm/chats/{t.id}/", {"do": "send", "body": "Yes, 8 to noon!"})
        self.client.logout()
        msgs = self.client.get(f"/w/{self.w.key}/chat/poll/?token={tok}&after=0", **ORIGIN).json()["messages"]
        self.assertEqual([m["body"] for m in msgs][-1], "Yes, 8 to noon!")
        self.assertEqual(self.client.get(f"/w/{self.w.key}/chat/poll/?token=nope", **ORIGIN).status_code, 404)

    def test_unanswered_chats_ask_how_to_reach_them_and_become_leads(self):
        r = self.post_json(f"/w/{self.w.key}/chat/start/", {"body": "How much for an oil change?"})
        tok = r.json()["token"]
        t = ChatThread.objects.get()
        self.assertFalse(chat.maybe_ask(t, self.w))
        later = timezone.now() + timedelta(minutes=5)
        self.assertTrue(chat.maybe_ask(t, self.w, now=later))
        self.assertFalse(chat.maybe_ask(t, self.w, now=later))  # once
        self.post_json(f"/w/{self.w.key}/chat/contact/", {"token": tok, "name": "Tom", "phone": "570-555-4444"})
        lead = Lead.objects.get()
        self.assertEqual((lead.came_by, lead.summary), ("chat", "How much for an oil change?"))
        self.assertIn("Chat so far", lead.activity.filter(kind=Activity.CHAT).first().body)

    def test_the_business_answers_only_its_own_chats(self):
        self.post_json(f"/w/{self.w.key}/chat/start/", {"body": "Hello"})
        t = ChatThread.objects.get()
        other = Client.objects.create(name="Other", agency=self.joe.agency, areas=["crm"])
        u = User.objects.create_user("joe", "joe@joesauto.com", "pw-12345-long")
        ClientAccess.objects.create(user=u, client=other)
        self.client.force_login(u)
        self.assertEqual(self.client.post(f"/my/inbox/{t.id}/", {"body": "hi"}).status_code, 404)
        ClientAccess.objects.filter(user=u).update(client=self.joe)
        self.assertEqual(self.client.post(f"/my/inbox/{t.id}/", {"body": "Hi from Joe"}).json()["ok"], True)
        self.assertContains(self.client.get("/my/inbox/"), "Website chats")
        self.assertEqual(self.client.get(f"/my/inbox/{t.id}/").json()["messages"][-1]["body"], "Hi from Joe")


class BookingTests(Base):
    def setUp(self):
        super().setUp()
        self.s = booking.settings_for(self.joe)
        self.s.on, self.s.tz, self.s.min_notice_hours, self.s.buffer_minutes, self.s.step_minutes = True, "America/New_York", 2, 0, 60
        self.s.hours = {"mon": [["09:00", "12:00"]]}
        self.s.save()
        self.svc = Service.objects.create(client=self.joe, name="Estimate", minutes=60)
        self.tz = hours.zone("America/New_York")
        self.now = datetime(2026, 12, 13, 12, 0, tzinfo=self.tz)  # a Sunday

    def test_open_times_follow_hours_notice_and_time_off(self):
        found = booking.slots(self.joe, self.svc, days=7, now=self.now)
        monday = [t.strftime("%H:%M") for t in found[datetime(2026, 12, 14).date()]]
        self.assertEqual(monday, ["09:00", "10:00", "11:00"])
        TimeOff.objects.create(client=self.joe, starts_at=datetime(2026, 12, 14, 10, 0, tzinfo=self.tz), ends_at=datetime(2026, 12, 14, 11, 0, tzinfo=self.tz))
        found = booking.slots(self.joe, self.svc, days=7, now=self.now)
        self.assertEqual([t.strftime("%H:%M") for t in found[datetime(2026, 12, 14).date()]], ["09:00", "11:00"])

    def test_booking_confirms_and_the_time_is_gone(self):
        start = datetime(2026, 12, 14, 9, 0, tzinfo=self.tz)
        with mock.patch("django.utils.timezone.now", return_value=self.now), mock.patch("crm.twilio.send_text") as txt:
            r = self.post_json(f"/w/{self.w.key}/book/", {"service": self.svc.id, "start": start.isoformat(), "name": "Ruth Yoder",
                                                           "email": "ruth@example.com", "phone": "5705550000"})
            self.assertTrue(r.json()["ok"], r.json())
            a = Appointment.objects.get()
            booking.confirm(a.id)
            r2 = self.post_json(f"/w/{self.w.key}/book/", {"service": self.svc.id, "start": start.isoformat(), "name": "Late",
                                                            "phone": "5705559999"})
        self.assertEqual(r2.status_code, 409)
        self.assertEqual((a.lead.came_by, a.person.name), ("booking", "Ruth Yoder"))
        to_customer = [m for m in mail.outbox if m.to == ["ruth@example.com"]]
        self.assertTrue(to_customer)
        self.assertEqual(to_customer[0].attachments[0][0], "appointment.ics")
        self.assertIn("Monday, December 14 at 9 AM", txt.call_args[0][2])
        self.assertTrue(any("New booking" in m.subject for m in mail.outbox))

    def test_the_customer_can_cancel_or_move_from_their_link(self):
        start = datetime(2026, 12, 14, 9, 0, tzinfo=self.tz)
        with mock.patch("django.utils.timezone.now", return_value=self.now):
            a = booking.book(self.joe, self.svc, start, name="Ruth", email="ruth@example.com")
            self.client.post(f"/w/a/{a.token}/", {"do": "move", "start": datetime(2026, 12, 14, 11, 0, tzinfo=self.tz).isoformat()})
            a.refresh_from_db()
            self.assertEqual(a.starts_at.astimezone(self.tz).hour, 11)
            self.client.post(f"/w/a/{a.token}/", {"do": "cancel"})
        a.refresh_from_db()
        self.assertEqual(a.status, Appointment.CANCELLED)

    def test_reminders_go_once_and_the_calendar_feed_works(self):
        start = timezone.now() + timedelta(hours=20)
        a = Appointment.objects.create(client=self.joe, service=self.svc, person=find_or_create_person(self.joe, email="r@example.com", name="R"),
                                       starts_at=start, ends_at=start + timedelta(hours=1))
        self.assertEqual(booking.send_reminders(), 1)
        self.assertEqual(booking.send_reminders(), 0)
        feed = self.client.get(f"/w/feed/{self.s.feed_token}.ics")
        self.assertContains(feed, "BEGIN:VEVENT")
        self.assertContains(feed, "Estimate")
        self.assertEqual(self.client.get("/w/feed/wrong.ics").status_code, 404)


class AutomationTests(Base):
    def person(self, phone="+15705551234", email="mary@example.com"):
        return find_or_create_person(self.joe, phone=phone, email=email, name="Mary Smith")

    def wf(self, key):
        wf = automation.from_template(self.joe, key)
        wf.on = True
        wf.save()
        return wf

    def test_nothing_runs_until_switched_on(self):
        automation.from_template(self.joe, "instant_reply")
        leads.ensure_lead(self.person(), "form")
        self.assertEqual(automation.fire("new_lead", Lead.objects.get(), value="form"), [])

    def test_instant_reply_texts_and_emails_with_opt_outs(self):
        self.wf("instant_reply")
        lead, _ = leads.ensure_lead(self.person(), "form")
        with mock.patch("crm.twilio.send_text") as txt, mock.patch("crm.hours.quiet", return_value=False):
            run, = automation.fire("new_lead", lead, value="form")
            automation.advance(run)
            automation.advance(run)  # a second worker: nothing more is sent
        txt.assert_called_once()
        self.assertIn("thanks for reaching out to Joe's Auto", txt.call_args[0][2])
        self.assertTrue(txt.call_args[0][2].endswith("Reply STOP to opt out."))
        email = [m for m in mail.outbox if m.to == ["mary@example.com"]][0]
        self.assertIn("/w/optout/", email.body)
        run.refresh_from_db()
        self.assertEqual(run.status, WorkflowRun.DONE)
        self.assertIsNone(Lead.objects.get().first_response_at)  # an automatic reply isn't a person answering

    def test_waits_quiet_hours_and_stopping_on_reply(self):
        self.wf("no_answer")
        lead, _ = leads.ensure_lead(self.person(), "call")
        with mock.patch("crm.twilio.send_text") as txt:
            run, = automation.fire("new_lead", lead, value="call")
            automation.advance(run)
            run.refresh_from_db()
            self.assertEqual(run.step, 1)
            self.assertGreater(run.next_at, timezone.now() + timedelta(hours=23))
            night = datetime(2026, 12, 15, 23, 30, tzinfo=hours.zone("America/New_York"))
            WorkflowRun.objects.filter(id=run.id).update(next_at=night - timedelta(minutes=1))
            automation.advance(run, now=night)
            run.refresh_from_db()
            self.assertEqual(run.next_at.astimezone(hours.zone("America/New_York")).hour, 8)
            txt.assert_not_called()
            automation.they_replied(lead.person, "text")
        run.refresh_from_db()
        self.assertEqual((run.status, run.stopped_reason), (WorkflowRun.STOPPED, "They replied by text"))

    def test_won_or_lost_stops_follow_ups_but_starts_stage_ones(self):
        self.wf("no_answer")
        thanks = Workflow.objects.create(client=self.joe, name="Thanks", trigger="stage", trigger_value="won", on=True,
                                         steps=[{"type": "task", "title": "Send a thank-you card", "due_hours": 24}])
        lead, _ = leads.ensure_lead(self.person(), "call")
        run, = automation.fire("new_lead", lead, value="call")
        leads.set_stage(lead, Lead.WON)
        run.refresh_from_db()
        self.assertEqual(run.status, WorkflowRun.STOPPED)
        self.assertEqual(WorkflowRun.objects.get(workflow=thanks).status, WorkflowRun.ACTIVE)

    def test_stop_by_text_means_no_more_texts(self):
        self.wf("instant_reply")
        p = self.person()
        with mock.patch("crm.twilio.valid_signature", return_value=True):
            self.client.post("/crm/twilio/sms/", {"To": "+15705550199", "From": "+15705551234", "Body": "STOP"})
        p.refresh_from_db()
        self.assertTrue(p.texts_off)
        with self.assertRaises(notify.NotSent):
            notify.text(p, "hello")

    def test_email_opt_out_link(self):
        p = self.person()
        url = notify.optout_url(p).replace("https://hub.gearboost.test", "")
        self.assertContains(self.client.get(url), "Stop follow-up emails")
        self.client.post(url)
        p.refresh_from_db()
        self.assertTrue(p.emails_off)
        with self.assertRaises(notify.NotSent):
            notify.email(p, "Hi", "Following up", marketing=True)

    def test_only_settings_people_turn_automations_on(self):
        wf = automation.from_template(self.joe, "quote_follow_up")
        u = User.objects.create_user("t", "t@test.com", "pw-12345-long")
        from core import areas
        areas.set_user_areas(u, ["crm"])
        self.client.force_login(u)
        self.client.post(f"/crm/automations/{wf.id}/", {"do": "on", "name": wf.name, "trigger": "stage", "trigger_value": "quoted",
                                                        "steps_json": json.dumps(wf.steps)})
        wf.refresh_from_db()
        self.assertFalse(wf.on)
        self.client.force_login(self.owner)
        self.client.post(f"/crm/automations/{wf.id}/", {"do": "on", "name": wf.name, "trigger": "stage", "trigger_value": "quoted",
                                                        "steps_json": json.dumps(wf.steps), "stop_on_reply": "1", "quiet_hours": "1"})
        wf.refresh_from_db()
        self.assertTrue(wf.on)
        self.assertEqual(wf.turned_on_by, "jared")


@override_settings(INBOUND_EMAIL_DOMAIN="replies.gearboost.test")
class InboundEmailTests(Base):
    def notification(self, to, body="Sounds good, Tuesday works.\n\nOn Mon, Joe wrote:\n> old", headers=""):
        raw = f"From: Mary <mary@example.com>\nTo: {to}\nSubject: Re: Your quote\n{headers}Content-Type: text/plain\n\n{body}"
        return {"mail": {"destination": [to]}, "receipt": {"spamVerdict": {"status": "PASS"}}, "content": raw}

    def test_replies_land_on_the_lead_stop_chasing_and_auto_reply_once(self):
        p = find_or_create_person(self.joe, email="mary@example.com", name="Mary")
        lead, _ = leads.ensure_lead(p, "form")
        chase = automation.from_template(self.joe, "no_answer")
        chase.on = True
        chase.save()
        run, = automation.fire("new_lead", lead, value="form")
        auto = automation.from_template(self.joe, "email_auto_reply")
        auto.on = True
        auto.save()
        to = notify.reply_address(p)
        self.assertTrue(to.endswith("@replies.gearboost.test"))
        self.assertEqual(inbound.handle(self.notification(to)), "ok")
        self.assertEqual(inbound.handle(self.notification(to)), "ok")
        last = lead.activity.filter(kind=Activity.EMAIL).first()
        self.assertIn("Tuesday works", last.body)
        self.assertNotIn("old", last.body)
        run.refresh_from_db()
        self.assertEqual(run.status, WorkflowRun.STOPPED)
        self.assertEqual(WorkflowRun.objects.filter(workflow=auto).count(), 1)  # once a day per person
        self.assertTrue(any(m.to == ["joe@joesauto.com"] and "Tuesday works" in m.body for m in mail.outbox))  # forwarded

    def test_never_auto_replies_to_robots(self):
        p = find_or_create_person(self.joe, email="mary@example.com", name="Mary")
        auto = automation.from_template(self.joe, "email_auto_reply")
        auto.on = True
        auto.save()
        inbound.handle(self.notification(notify.reply_address(p), "I'm out of office", "Auto-Submitted: auto-replied\n"))
        self.assertFalse(WorkflowRun.objects.exists())
        self.assertEqual(inbound.handle(self.notification("someone@else.test")), "unknown address")

    def test_the_webhook_checks_amazons_signature(self):
        r = self.client.post("/crm/ses/inbound/", json.dumps({"Type": "Notification", "Message": "{}"}), content_type="application/json")
        self.assertEqual(r.status_code, 403)


@override_settings(**SETTINGS)
class PagesTests(Base):
    def test_lead_rocket_pages_open(self):
        self.w.chat_on = True
        self.w.save()
        f = forms_.new_form(self.joe, "contact")
        wf = automation.from_template(self.joe, "quote_follow_up")
        Service.objects.create(client=self.joe, name="Estimate")
        self.client.force_login(self.owner)
        for url in (f"/crm/sites/{self.site.id}/website/", f"/crm/sites/{self.site.id}/forms/", f"/crm/forms/{f.id}/",
                    f"/crm/forms/{f.id}/entries/", f"/crm/sites/{self.site.id}/inbox/", "/crm/inbox/", "/crm/bookings/",
                    f"/crm/sites/{self.site.id}/bookings/", f"/crm/sites/{self.site.id}/automations/", f"/crm/automations/{wf.id}/",
                    f"/w/{self.w.key}/loader.js", f"/w/{self.w.key}/chat/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        booking.settings_for(self.joe).__class__.objects.filter(client=self.joe).update(on=True)
        self.assertContains(self.client.get(f"/w/{self.w.key}/book/"), "Estimate")
