import csv
import io

from django.contrib.auth.models import User
from django.utils import timezone

from core.crypto import encrypt
from core.models import Client, Site
from crm.models import ContactExport, ContactTag, Lead
from crm.tests import LeadRocketTests
from data.models import Person


class ContactBook(LeadRocketTests):
    """Runs on the CRM tests' own setup; only the tests named here."""

    def person(self, client, name, email="", phone="", **kw):
        now = timezone.now()
        return Person.objects.create(client=client, name=name, email_enc=encrypt(email) if email else "", phone_enc=encrypt(phone) if phone else "",
                                     first_seen=now, last_seen=now, **kw)

    def test_contact_book(self):
        joe = self.site.client
        other = Client.objects.create(name="Other Shop", areas=["seo", "crm"])
        site2 = Site.objects.create(name="Other", url="https://other.test/", client=other)
        self.client.force_login(self.owner)
        Lead.objects.all().delete()
        Person.objects.all().delete()
        ann = self.person(joe, "=HYPERLINK(1)", "ann@x.test", "+15705550123", first_medium="organic")
        bob = self.person(joe, "Bob Stone", "bob@x.test", emails_off=True)
        zed = self.person(other, "Zed", "zed@x.test")
        self.person(other, "Nobody")
        Lead.objects.create(client=joe, person=ann, created_at=timezone.now(), title="Brakes", summary="Needs brakes", stage=Lead.WON, value_cents=12500)
        book = self.client.get("/crm/contacts/")
        self.assertContains(book, "3 people shown")
        self.assertContains(book, "(570) 555-0123")
        self.assertNotContains(book, "Nobody")
        mine = self.client.get(f"/crm/sites/{self.site.id}/contacts/")
        self.assertNotContains(mine, "zed@x.test")
        self.assertContains(self.client.get("/crm/contacts/?q=5550123"), "1 person shown")
        self.assertContains(self.client.get("/crm/contacts/?stage=won"), "1 person shown")
        # tags stay inside the client the page is for
        self.client.post(f"/crm/sites/{self.site.id}/contacts/", {"do": "tag", "name": "Repeat  buyer", "pick": [ann.id, zed.id]})
        self.client.post("/crm/contacts/", {"do": "tag", "name": "repeat buyer", "pick": [ann.id, bob.id]})
        self.assertEqual(sorted(ContactTag.objects.values_list("person__name", "name")), [("=HYPERLINK(1)", "Repeat buyer"), ("Bob Stone", "Repeat buyer")])
        # emails leave out people who said stop
        self.assertEqual(sorted(self.client.post("/crm/contacts/take/", {"what": "emails"}).json()["emails"]), ["ann@x.test", "zed@x.test"])
        self.assertEqual(self.client.post(f"/crm/sites/{self.site.id}/contacts/take/", {"what": "emails", "pick": [zed.id, bob.id, ann.id]}).json()["emails"], ["ann@x.test"])
        r = self.client.post("/crm/contacts/take/", {"what": "spreadsheet", "tag": "Repeat buyer"})
        rows = list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 2)
        row = next(x for x in rows if x["Email"] == "ann@x.test")
        self.assertEqual((row["First name"], row["Phone"], row["Won value"], row["Tags"]), ("'=HYPERLINK(1)", "(570) 555-0123", "125.00", "Repeat buyer"))
        self.assertEqual(ContactExport.objects.count(), 3)
        self.assertEqual(ContactExport.objects.first().by, self.owner)
        self.assertEqual(self.client.get("/crm/contacts/take/").status_code, 405)
        self.assertEqual(site2.client, other)

    def test_our_own_sales_stay_apart(self):
        self.client.force_login(self.owner)
        us = Client.objects.create(name="GearBoost", areas=["seo", "crm"], is_us=True)
        Site.objects.create(name="GB", url="https://gb.test/", client=us)
        Lead.objects.create(client=us, person=self.person(us, "Prospect Pete", "pete@x.test"), title="New site", created_at=timezone.now())
        self.assertNotContains(self.client.get("/crm/board/"), "Prospect Pete")
        self.assertContains(self.client.get("/crm/board/?who=us"), "Prospect Pete")


# keep the inherited tests from running twice
for _n in [n for n in dir(LeadRocketTests) if n.startswith("test_")]:
    setattr(ContactBook, _n, None)
del LeadRocketTests
