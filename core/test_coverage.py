"""Every issue gets a fix or a plain reason. Each test is a way issues used to be left without either."""
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.utils import timezone

from core import coverage, fixer
from core.models import Fix, Issue, Page
from core.tasks import generate_site_fixes
from core.tests import Base


def good(site, page, kind, target, old, source, others, live):
    return Fix.objects.create(site=site, page=page, kind=kind, target=target, new_value="x", source_issue=source)


def bad(site, page, kind, target, old, source, others, live):
    return Fix.objects.create(site=site, page=page, kind=kind, target=target, new_value="x", source_issue=source,
                              status=Fix.REJECTED, decided_by="reviewer", reviewer_notes="Too long.", decided_at=timezone.now())


class Coverage(Base):
    def setUp(self):
        super().setUp()
        self.site.pages.all().delete()
        self.site.issues.all().delete()
        for p in (mock.patch("core.ai.ai_enabled", return_value=True),):
            p.start()
            self.addCleanup(p.stop)

    def page(self, path="/a/", code="meta_missing", **kw):
        p = Page.objects.create(site=self.site, url=self.site.url.rstrip("/") + path, **{
            "status_code": 200, "title": "A page about brakes", "page_type": "service", "inbound_link_count": 5, **kw})
        if code:
            Issue.objects.create(site=self.site, page=p, code=code, severity="warning", title=code)
        return p

    def states(self):
        return {i.code: i.state for i in coverage.explain(self.site)}

    def run_with(self, propose, **kw):
        with mock.patch("core.fixer.propose_one", side_effect=propose):
            return fixer.generate_fixes(self.site, **kw)

    def test_a_fresh_edit_doesnt_stop_gaps_being_filled(self):
        p = self.page(wp_modified_at=timezone.now())
        Issue.objects.create(site=self.site, page=p, code="title_short", severity="notice", title="Short")
        self.run_with(good)
        self.assertEqual(list(Fix.objects.values_list("kind", flat=True)), [Fix.META])  # empty description filled, their title left
        self.assertEqual(self.states(), {"meta_missing": "waiting", "title_short": "held"})
        self.run_with(good, asked=True)
        self.assertEqual(self.states()["title_short"], "waiting")

    def test_drafts_that_fail_dont_use_up_the_limit(self):
        for n in range(6):
            self.page(f"/p{n}/")
        calls = iter([bad, bad, good, good, good, good])
        r = self.run_with(lambda *a: next(calls)(*a), limit=3)
        self.assertEqual((r["created"], r["more"]), (3, True))

    def test_the_rest_are_written_in_further_runs(self):
        for n in range(7):
            self.page(f"/p{n}/")
        with mock.patch("core.fixer.propose_one", side_effect=good), mock.patch("core.fixer.conf.get", return_value=2):
            generate_site_fixes(self.site.id)
        self.assertEqual(Fix.objects.count(), 7)

    def test_it_stops_somewhere(self):
        for n in range(30):
            self.page(f"/p{n}/")
        with mock.patch("core.fixer.propose_one", side_effect=good), mock.patch("core.fixer.conf.get", return_value=2):
            generate_site_fixes(self.site.id)
        self.assertEqual(Fix.objects.count(), 10)

    def test_a_failed_draft_says_why_and_can_be_tried_again_but_a_persons_no_stands(self):
        self.page()
        self.run_with(bad)
        i = coverage.explain(self.site)[0]
        self.assertEqual((i.state, i.state_note), ("failed", "Too long."))
        self.assertEqual(self.run_with(good, asked=True)["created"], 0)  # not twice in a day
        Fix.objects.update(created_at=timezone.now() - timedelta(days=2))
        self.assertEqual(self.run_with(good)["created"], 0)              # the nightly run leaves it
        self.assertEqual(self.run_with(good, asked=True)["created"], 1)
        Fix.objects.update(status=Fix.REJECTED, decided_by="you")
        self.assertEqual(self.run_with(good, asked=True)["created"], 0)
        self.assertEqual(self.states()["meta_missing"], "no")

    def test_when_nothing_fits_it_says_so_once(self):
        p = self.page("/legal/", code=None, page_type="legal")
        Issue.objects.create(site=self.site, page=p, code="links_broken", severity="critical", title="1 broken", detail="https://joesauto.test/gone/")
        with mock.patch("core.fixer.propose_one", return_value=None) as asked:
            fixer.generate_fixes(self.site)
            fixer.generate_fixes(self.site)
        self.assertEqual(asked.call_count, 1)
        i = coverage.explain(self.site)[0]
        self.assertEqual(i.state, "person")
        self.assertIn("Pick one", i.state_note)
        self.assertFalse(Fix.objects.get().passed_validation)

    def test_every_check_has_an_answer(self):
        import re
        from pathlib import Path
        from django.conf import settings
        codes = set(re.findall(r'add\(\w+, "(\w+)"', (Path(settings.BASE_DIR) / "core" / "checks.py").read_text()))
        self.assertGreater(len(codes), 30)
        self.assertEqual(codes - set(coverage.KIND) - set(coverage.BY_HAND) - {"http_error", "not_indexed"}, set())

    def test_one_image_on_two_pages_needs_one_fix(self):
        for path in ("/a/", "/b/"):
            self.page(path, code="img_alt_missing", images_missing_alt=["https://joesauto.test/x.jpg"])
        self.run_with(good)
        self.assertEqual(Fix.objects.count(), 1)
        self.assertEqual({i.state for i in coverage.explain(self.site)}, {"waiting"})

    def test_the_fixes_and_issues_pages_explain_themselves(self):
        self.client.force_login(User.objects.create_user("t", password="x", is_staff=True, is_superuser=True))
        self.page(code="thin_content")
        self.page("/cart/", page_type="utility")
        page = self.client.get(f"/sites/{self.site.id}/fixes/")
        self.assertContains(page, "No fixes to approve")
        self.assertNotContains(page, "code=thin_content")  # issues aren't mixed in with fixes
        self.assertContains(page, "1 other issue needs a person.")
        todo = self.client.get(f"/sites/{self.site.id}/fixes/?tab=byhand")
        self.assertContains(todo, "Add what a customer would ask")
        self.assertNotContains(todo, "No fixes to approve")
        self.assertContains(self.client.get(f"/sites/{self.site.id}/issues/"), "left alone")
        self.assertContains(self.client.get(f"/sites/{self.site.id}/issues/?code=meta_missing"), "Left alone")
        person = self.client.get(f"/sites/{self.site.id}/issues/?show=person")
        self.assertContains(person, "code=thin_content")
        self.assertNotContains(person, "code=meta_missing")
