import json
from unittest import mock

import httpx
from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from core.models import Agency, AppSettings, Client, Site

from . import listings
from .models import BusinessInfo, Listing

STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}

GOOD = """<html><head><script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"AutoRepair",
"name":"Joe's Auto, LLC","telephone":"+1 570-555-0100","url":"https://www.joesauto.com/",
"address":{"@type":"PostalAddress","streetAddress":"12 Main Street","addressLocality":"Wellsboro","postalCode":"16901"}}]}</script></head></html>"""
OLD = GOOD.replace("570-555-0100", "570-555-9999").replace("12 Main Street", "40 Water St")
TEXT_ONLY = "<html><body><h1>Joe's Auto</h1><p>Call (570) 555-0100 · 12 Main St, Wellsboro</p></body></html>"


def pages(mapping):
    def handler(request):
        status, body = mapping.get(str(request.url), (404, ""))
        return httpx.Response(status, text=body)
    return httpx.MockTransport(handler)


@override_settings(STORAGES=STATIC)
class ListingTests(TestCase):
    def setUp(self):
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.joe = Client.objects.create(name="Joe's Auto", agency=gb, areas=["seo", "local"])
        self.site = Site.objects.create(name="Joe's", url="https://joesauto.com/", client=self.joe)
        self.joe.main_site = self.site
        self.joe.save()
        app = AppSettings.load()
        app.areas_live = ["seo", "local"]
        app.save()
        BusinessInfo.objects.create(client=self.joe, name="Joe's Auto", street="12 Main St", city="Wellsboro", region="PA",
                                    postal="16901", phone="(570) 555-0100", website="https://joesauto.com",
                                    hours={"mon": [["08:00", "17:00"]]})
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")
        self.addCleanup(setattr, listings, "TRANSPORT", None)

    def test_small_differences_dont_count_but_real_ones_do(self):
        info = BusinessInfo.objects.get()
        same = {"name": "Joe's Auto LLC", "phone": "+15705550100", "street": "12 Main Street", "postal": "16901-1234", "website": "http://www.joesauto.com/"}
        self.assertEqual(listings.compare(info, same), [])
        issues = listings.compare(info, {**same, "phone": "570 555 9999", "street": "40 Water St"})
        self.assertEqual(len(issues), 2)
        self.assertIn("should be (570) 555-0100", issues[0])

    def test_checking_pages(self):
        listings.TRANSPORT = pages({"https://joesauto.com/": (200, TEXT_ONLY), "https://www.yelp.com/biz/joes": (403, "blocked"),
                                    "https://www.facebook.com/joes": (200, OLD), "https://www.bbb.org/joes": (200, GOOD)})
        rows = {r.directory: r for r in listings.ensure_listings(self.joe)}
        for key, url in (("yelp", "https://www.yelp.com/biz/joes"), ("facebook", "https://www.facebook.com/joes"), ("bbb", "https://www.bbb.org/joes")):
            rows[key].url = url
            rows[key].save()
        listings.check_all(self.joe)
        got = dict(Listing.objects.filter(client=self.joe).values_list("directory", "status"))
        self.assertEqual(got["website"], "match")
        self.assertEqual(got["bbb"], "match")
        self.assertEqual(got["facebook"], "mismatch")
        self.assertEqual(got["yelp"], "manual")
        self.assertEqual(got["bing"], "missing")       # no link yet
        self.assertEqual(got["google"], "error")       # profile not linked
        self.assertEqual(listings.score(self.joe), 25)

    def test_the_team_can_override_a_check_by_hand(self):
        self.client.force_login(self.owner)
        listings.ensure_listings(self.joe)
        yelp = Listing.objects.get(client=self.joe, directory="yelp")
        self.client.post(f"/local/sites/{self.site.id}/listings/", {"do": "ok", "id": yelp.id})
        yelp.refresh_from_db()
        self.assertEqual((yelp.status, yelp.checked_by), ("match", "jared"))
        self.assertContains(self.client.get(f"/local/sites/{self.site.id}/listings/"), "Looks right")

    def test_sending_details_to_google_and_the_website(self):
        info = BusinessInfo.objects.get()
        fields = listings.google_fields(info)
        self.assertEqual(fields["phoneNumbers"]["primaryPhone"], "(570) 555-0100")
        self.assertEqual(fields["regularHours"]["periods"][0]["openDay"], "MONDAY")
        self.assertNotIn("storefrontAddress", fields)  # address changes stay in Google's own screens
        sch = listings.schema(info)
        self.assertEqual((sch["@type"], sch["address"]["postalCode"]), ("LocalBusiness", "16901"))
        info.service_area = True
        self.assertNotIn("address", listings.schema(info))
        with mock.patch("core.connector._plugin_at_least", return_value=True), mock.patch("core.connector.call") as call:
            self.assertEqual(listings.send_to_website(self.joe), "")
        self.assertEqual(call.call_args[0][2], "/schema")
