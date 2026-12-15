import io
import json
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image

from core.crypto import encrypt
from core.models import Agency, AppSettings, Client, Site, SiteConnector

from . import editing, html
from .models import Item, Revision

STATIC = {"default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
          "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


def png(w=3000, h=2000, exif=False):
    img = Image.new("RGB", (w, h), (180, 70, 30))
    buf = io.BytesIO()
    if exif:
        ex = Image.Exif()
        ex[0x8825] = {1: "N"}   # GPS
        img.save(buf, "JPEG", exif=ex)
    else:
        img.save(buf, "PNG")
    return buf.getvalue()


@override_settings(STORAGES=STATIC)
class EditorTests(TestCase):
    def setUp(self):
        gb = Agency.objects.get_or_create(name="GearBoost Marketing")[0]
        self.joe = Client.objects.create(name="Joe's Auto", agency=gb, areas=["seo", "local", "content"])
        self.site = Site.objects.create(name="Joe's", url="https://joesauto.com/", client=self.joe)
        self.joe.main_site = self.site
        self.joe.save()
        app = AppSettings.load()
        app.areas_live = ["seo", "local", "content"]
        app.save()
        self.owner = User.objects.create_superuser("jared", "j@test.com", "pw-12345-long")
        self.tristan = User.objects.create_user("tristan", "t@test.com", "pw-12345-long", is_staff=True)
        from core import areas
        areas.set_user_areas(self.tristan, ["seo", "content"])
        self.client.force_login(self.owner)
        self.it = Item.objects.create(client=self.joe, kind="blog", due=timezone.localdate(), title="Brake cost")

    def url(self, tail=""):
        return f"/content/items/{self.it.id}/{tail}"

    # ---------------------------------------------------------------- cleaning

    def test_html_is_cleaned_on_save(self):
        dirty = ('<h2 onclick="x()">Hi</h2><script>alert(1)</script><p style="text-align: center">ok</p><p style="color:red">c</p>'
                 '<a href="javascript:alert(1)">j</a><img src="x" onerror="alert(1)" alt="a"><iframe src="https://evil.test/"></iframe>'
                 '<div data-youtube-video><iframe src="https://www.youtube-nocookie.com/embed/abcdefghijk"></iframe></div>')
        self.client.post(self.url(), {"do": "save", "title": "T", "body": dirty, "version": editing.version(self.it)})
        self.it.refresh_from_db()
        b = self.it.body
        for bad in ("onclick", "<script", "javascript:", "onerror", "evil.test", "color:red"):
            self.assertNotIn(bad, b)
        self.assertIn('style="text-align: center"', b)
        self.assertIn("youtube-nocookie.com/embed/abcdefghijk", b)
        self.assertEqual(self.it.body_format, "html")

    def test_old_markdown_items_open_in_the_editor(self):
        self.it.body = "## Why\n\n- [ ] Check pads\n\nSome **bold** text."
        self.it.save()
        r = self.client.get(self.url())
        self.assertTemplateUsed(r, "content/editor.html")
        self.assertContains(r, "&lt;h2&gt;Why&lt;/h2&gt;")
        self.assertContains(r, "taskItem")

    def test_social_posts_open_in_post_rocket(self):
        s = Item.objects.create(client=self.joe, kind="social", due=timezone.localdate())
        self.assertRedirects(self.client.get(f"/content/items/{s.id}/"), f"/social/posts/{s.id}/", fetch_redirect_response=False)

    # ---------------------------------------------------------------- saving, history, conflicts

    def test_autosave_keeps_one_revision_per_ten_minutes_and_returns_a_new_version(self):
        v = editing.version(self.it)
        r = self.client.post(self.url("autosave/"), {"title": "Brake cost", "body": "<p>One</p>", "version": v})
        self.assertEqual(r.status_code, 200)
        v2 = r.json()["version"]
        self.assertNotEqual(v, v2)
        self.client.post(self.url("autosave/"), {"title": "Brake cost", "body": "<p>One two</p>", "version": v2})
        self.assertEqual(Revision.objects.filter(item=self.it).count(), 1)
        self.assertEqual(Revision.objects.get().body, "<p>One two</p>")
        self.client.post(self.url(), {"do": "save", "title": "Brake cost", "body": "<p>One two three</p>",
                                      "version": Item.objects.get(id=self.it.id).updated_at.isoformat()})
        self.assertEqual([r.note for r in Revision.objects.filter(item=self.it)], ["Saved", "Autosave"])

    def test_two_people_editing_never_overwrite_each_other(self):
        v = editing.version(self.it)
        self.client.force_login(self.tristan)
        self.client.post(self.url("autosave/"), {"title": "Brake cost", "body": "<p>Tristan's text</p>", "version": v})
        self.client.force_login(self.owner)
        r = self.client.post(self.url("autosave/"), {"title": "Brake cost", "body": "<p>Jared's text</p>", "version": v})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["by"], "tristan")
        self.client.post(self.url(), {"do": "save", "title": "Brake cost", "body": "<p>Jared's text</p>", "version": v})
        self.it.refresh_from_db()
        self.assertEqual(self.it.body, "<p>Tristan's text</p>")
        mine = Revision.objects.get(item=self.it, note__startswith="Your copy")
        self.assertEqual(mine.body, "<p>Jared's text</p>")
        d = self.client.get(self.url(f"revisions/?id={mine.id}")).json()
        self.assertEqual(d["body"], "<p>Jared's text</p>")

    def test_ai_draft_keeps_the_previous_text_in_history(self):
        self.it.body, self.it.body_format = "<p>My first go</p>", "html"
        self.it.save()
        with override_settings(ANTHROPIC_API_KEY="k"), mock.patch("core.ai._call_tool", return_value={"title": "x", "body": "## A\n\nNew"}):
            self.client.post(self.url(), {"do": "draft", "version": editing.version(self.it)})
        notes = list(Revision.objects.filter(item=self.it).values_list("note", "body"))
        self.assertIn(("Before AI draft", "<p>My first go</p>"), notes)

    def test_rewrite_selection(self):
        with override_settings(ANTHROPIC_API_KEY="k"), mock.patch("core.ai._call_tool", return_value={"text": "Brakes cost about $300."}) as call:
            r = self.client.post(self.url("rewrite/"), {"action": "shorter", "text": "Brakes, in general, tend to cost roughly $300."})
        self.assertEqual(r.json()["text"], "Brakes cost about $300.")
        self.assertIn("shorter", call.call_args[0][2])
        self.assertEqual(self.client.post(self.url("rewrite/"), {"action": "hack", "text": "x"}).status_code, 400)

    # ---------------------------------------------------------------- WordPress

    def test_wordpress_gets_every_field(self):
        SiteConnector.objects.create(site=self.site, secret_enc=encrypt("s"), plugin_version="1.6.0", last_ok_at=timezone.now())
        self.client.post(self.url(), {
            "do": "save", "title": "How much do brakes cost?", "version": editing.version(self.it),
            "body": '<h2>Short answer</h2><p>About $300.</p><figure class="qr-figure"><img src="https://joesauto.com/wp-content/uploads/a.jpg" alt="Pads" data-wp-id="41" class="wp-image-41"><figcaption>New pads</figcaption></figure>'
                    '<div data-youtube-video><iframe src="https://www.youtube-nocookie.com/embed/abcdefghijk"></iframe></div>'
                    '<ul data-type="taskList"><li data-type="taskItem" data-checked="false"><label><input type="checkbox"></label><div><p>Squeal</p></div></li></ul>',
            "slug": "Brake Cost Guide!", "excerpt": "What brakes cost.", "meta_title": "Brake cost in Sharon PA", "meta_description": "d" * 130,
            "focus_keyword": "brake cost", "categories": "Brakes, maintenance, brakes", "tags": "winter", "featured": json.dumps({"id": 41, "url": "https://joesauto.com/a.jpg", "alt": "Pads"})})
        with mock.patch("core.connector.call", return_value={"post_id": 9, "edit_url": "https://joesauto.com/wp-admin/post.php?post=9"}) as call:
            self.client.post(self.url(), {"do": "wordpress", "version": Item.objects.get(id=self.it.id).updated_at.isoformat()})
        p = call.call_args[0][3]
        self.assertEqual((p["slug"], p["categories"], p["tags"], p["featured_id"]), ("brake-cost-guide", ["Brakes", "maintenance"], ["winter"], 41))
        self.assertEqual((p["meta_title"], p["focus_keyword"]), ("Brake cost in Sharon PA", "brake cost"))
        self.assertIn("<p>https://www.youtube.com/watch?v=abcdefghijk</p>", p["html"])
        self.assertIn("☐ Squeal", p["html"])
        self.assertIn('class="wp-image-41"', p["html"])
        self.assertNotIn("iframe", p["html"])

    def test_lead_magnet_pdf_from_the_editor(self):
        mag = Item.objects.create(client=self.joe, kind="magnet", due=timezone.localdate(), title="Winter checklist", status="approved",
                                  body_format="html", pdf_token="tok123",
                                  body='<h2>Before snow</h2><ul data-type="taskList"><li data-type="taskItem" data-checked="false"><p>Tires</p></li></ul>')
        self.assertEqual(editing.body_markdown(mag), "# Before snow\n\n- [ ] Tires")
        self.client.logout()
        r = self.client.get("/p/m/tok123.pdf")
        self.assertEqual(r["Content-Type"], "application/pdf")

    # ---------------------------------------------------------------- WordPress media library

    def test_media_library_goes_through_the_plugin(self):
        self.assertEqual(self.client.get(f"/images/sites/{self.site.id}/library/").status_code, 409)
        SiteConnector.objects.create(site=self.site, secret_enc=encrypt("s"), plugin_version="1.6.0", last_ok_at=timezone.now())
        with mock.patch("core.connector.call", return_value={"items": [{"id": 3, "url": "https://joesauto.com/a.jpg"}], "pages": 1}) as call:
            r = self.client.get(f"/images/sites/{self.site.id}/library/?q=brake")
        self.assertEqual(r.json()["items"][0]["id"], 3)
        self.assertEqual(call.call_args[0][2:4], ("/media", {"search": "brake", "page": 1, "per_page": 40}))

    def test_uploads_are_resized_and_cleaned_before_wordpress(self):
        SiteConnector.objects.create(site=self.site, secret_enc=encrypt("s"), plugin_version="1.6.0", last_ok_at=timezone.now())
        from django.core.files.uploadedfile import SimpleUploadedFile
        import base64
        with mock.patch("core.connector.call", return_value={"id": 5, "url": "https://joesauto.com/b.jpg"}) as call:
            r = self.client.post(f"/images/sites/{self.site.id}/upload/", {"file": SimpleUploadedFile("Shop Front.jpg", png(4000, 3000, exif=True), "image/jpeg")})
        self.assertEqual(r.status_code, 200)
        sent = call.call_args[0][3]
        img = Image.open(io.BytesIO(base64.b64decode(sent["data"])))
        self.assertEqual(max(img.size), 2400)
        self.assertNotIn(0x8825, img.getexif())
        self.assertEqual(sent["filename"], "Shop Front.jpg")
        bad = self.client.post(f"/images/sites/{self.site.id}/upload/", {"file": SimpleUploadedFile("x.jpg", b"<?php echo 1; ?>", "image/jpeg")})
        self.assertEqual(bad.status_code, 400)

    def test_html_helpers(self):
        self.assertEqual(html.words("<p>One two</p><p>three</p>"), 3)
        self.assertEqual(editing._list("a, b;; A ,c"), ["a", "b", "c"])
