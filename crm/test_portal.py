from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from core import areas, invites
from core.models import Agency, AppSettings, Client, ClientAccess, Invite, Site
from data.ingest import find_or_create_person

from . import leads
from .models import Activity, Call, Lead

STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


@override_settings(STORAGES=STATIC)
class PortalTests(TestCase):
    def setUp(self):
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.joe = Client.objects.create(name="Joe's Auto", agency=gb, areas=["seo", "crm"])
        self.site = Site.objects.create(name="Joe's", url="https://joesauto.com/", client=self.joe)
        self.joe.main_site = self.site
        self.joe.save()
        self.other = Client.objects.create(name="Other Shop", agency=gb, areas=["seo", "crm"])
        osite = Site.objects.create(name="Other", url="https://other.test/", client=self.other)
        self.other.main_site = osite
        self.other.save()
        app = AppSettings.load()
        app.areas_live = ["seo", "crm"]
        app.save()
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")
        self.lead, _ = leads.ensure_lead(find_or_create_person(self.joe, email="mary@x.test", name="Mary"), "form", summary="Brakes squeal")
        self.theirs, _ = leads.ensure_lead(find_or_create_person(self.other, email="sam@x.test", name="Sam"), "form")
        self.joe_user = User.objects.create_user("joe", "joe@joesauto.com", "pw-12345-long")
        ClientAccess.objects.create(user=self.joe_user, client=self.joe)

    def test_invite_from_lead_rocket_becomes_portal_access(self):
        self.client.force_login(self.owner)
        with mock.patch.object(invites, "send", return_value=False):
            r = self.client.post(f"/crm/sites/{self.site.id}/setup/", {"do": "portal_invite", "email": "desk@joesauto.com", "name": "Front Desk"}, follow=True)
        inv = Invite.objects.get(email="desk@joesauto.com")
        self.assertEqual((inv.client, inv.client_can_edit, inv.is_staff), (self.joe, False, False))
        self.client.logout()
        token = invites.new_token(inv)
        inv.save()
        page = self.client.get(f"/invite/{token}/")
        self.assertContains(page, "Lead Rocket")
        self.client.post(f"/invite/{token}/", {"username": "desk", "first_name": "Front", "last_name": "Desk",
                                               "password": "a-long-password-1", "password2": "a-long-password-1"})
        u = User.objects.get(username="desk")
        self.assertEqual((u.is_staff, u.client_access.client, u.client_access.can_edit), (False, self.joe, False))
        self.assertEqual(areas.user_keys(u), set())

    def test_a_client_user_sees_only_their_own_business(self):
        self.client.force_login(self.joe_user)
        home = self.client.get("/my/")
        self.assertContains(home, "Mary")
        self.assertNotContains(home, "Sam")
        self.assertNotContains(home, "Other Shop")
        self.assertEqual(self.client.get(f"/my/leads/{self.lead.id}/").status_code, 200)
        self.assertEqual(self.client.get(f"/my/leads/{self.theirs.id}/").status_code, 404)
        for url in ("/", "/seo/", "/crm/today/", f"/crm/leads/{self.lead.id}/", "/clients/", "/settings/", "/success/", f"/sites/{self.site.id}/", "/billing/"):
            r = self.client.get(url)
            self.assertEqual((url, r.status_code, r.get("Location")), (url, 302, "/my/"), url)
        page = self.client.get("/account/")
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Other Shop")
        self.assertNotContains(page, 'class="rail"')

    def test_client_users_can_work_their_leads_unless_look_only(self):
        self.client.force_login(self.joe_user)
        self.client.post(f"/my/leads/{self.lead.id}/", {"do": "log", "kind": "call_out", "body": "Booked for Tuesday"})
        self.lead.refresh_from_db()
        self.assertEqual(self.lead.stage, Lead.CONTACTED)
        self.assertTrue(Activity.objects.filter(lead=self.lead, by=self.joe_user, body="Booked for Tuesday").exists())
        self.client.post(f"/my/leads/{self.lead.id}/", {"do": "stage", "stage": "won", "value": "$450"})
        self.lead.refresh_from_db()
        self.assertEqual((self.lead.stage, self.lead.value_cents), (Lead.WON, 45000))
        ClientAccess.objects.filter(user=self.joe_user).update(can_edit=False)
        self.client.post(f"/my/leads/{self.lead.id}/", {"do": "stage", "stage": "lost"})
        self.lead.refresh_from_db()
        self.assertEqual(self.lead.stage, Lead.WON)
        self.client.post(f"/my/leads/{self.theirs.id}/", {"do": "stage", "stage": "lost"})
        self.theirs.refresh_from_db()
        self.assertEqual(self.theirs.stage, Lead.NEW)

    def test_recordings_only_for_their_own_calls(self):
        c = Call.objects.create(client=self.other, call_sid="CA1", started_at=timezone.now(), recording_sid="RE" + "a" * 32)
        self.client.force_login(self.joe_user)
        self.assertEqual(self.client.get(f"/my/calls/{c.id}/recording/").status_code, 404)

    def test_staff_never_land_in_the_portal_and_removal_locks_them_out(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get("/my/").status_code, 404)
        acc = ClientAccess.objects.get(user=self.joe_user)
        self.client.post(f"/crm/sites/{self.site.id}/setup/", {"do": "portal_remove", "id": acc.id})
        self.joe_user.refresh_from_db()
        self.assertFalse(self.joe_user.is_active)
        self.assertFalse(ClientAccess.objects.filter(user=self.joe_user).exists())
