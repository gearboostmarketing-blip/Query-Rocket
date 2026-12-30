"""What is happening with every issue: is a fix waiting, live, blocked, or is it a job for a person?

Query Rocket used to list issues and fixes separately, so an issue without a fix looked like a fault. Every issue now
gets one plain answer here, shown in Site audit. The Fixes page lists only changes that can be approved."""
from collections import defaultdict
from datetime import timedelta

from django.utils import timezone

from . import ai, technical
from .models import Fix, Issue, PageDaily

WAITING, LIVE, NEXT, DRAFT_FAILED, YOU_SAID_NO, HELD, SETUP, PERSON, LEFT = (
    "waiting", "live", "next", "failed", "no", "held", "setup", "person", "left")
LABELS = {WAITING: "Fix ready", LIVE: "Fixed, waiting for the next crawl", NEXT: "Fix not written yet", DRAFT_FAILED: "Draft didn't pass",
          YOU_SAID_NO: "You rejected the fix", HELD: "On hold", SETUP: "Needs one setup step", PERSON: "Need to fix by hand", LEFT: "Left alone"}
# Shown in this order: what someone can act on first.
ORDER = [WAITING, DRAFT_FAILED, SETUP, PERSON, HELD, NEXT, YOU_SAID_NO, LIVE, LEFT]

# Query Rocket can make the change, or only a person can. Issues left alone are in neither.
BY_US = (WAITING, NEXT, LIVE, DRAFT_FAILED, HELD, YOU_SAID_NO)
BY_PERSON = (PERSON, SETUP)

KIND = {"title_missing": Fix.TITLE, "title_too_wide": Fix.TITLE, "title_duplicate": Fix.TITLE, "title_short": Fix.TITLE,
        "meta_missing": Fix.META, "meta_too_wide": Fix.META, "meta_duplicate": Fix.META, "img_alt_missing": Fix.ALT,
        "links_broken": Fix.LINK, "links_redirect": Fix.REDIRECTED_LINK, "local_schema_missing": Fix.SCHEMA,
        "canonical_broken": Fix.CANONICAL, "canonical_to_noindex": Fix.CANONICAL, "canonical_missing": Fix.CANONICAL,
        "orphan": Fix.INTERNAL_LINK, **technical.KIND}

# What a person has to do, step by step, for issues Query Rocket can't change from here: words, hosting and design.
BY_HAND = {
    "thin_content": ["Open the page in WordPress.", "Add what a customer would ask: what it is, who it's for, what it costs, how long it takes.",
                     "Aim for a few helpful paragraphs. Don't pad it."],
    "slow_response": ["This is the server, not the page. Open a page twice: if the second load is fast, caching works.",
                      "In WordPress, make sure the cache plugin is on.", "If it's still slow, ask the host to check the server's memory and database."],
    "cwv_poor": ["Open the Speed tab and look at the biggest wins for this page.", "Large pictures: upload smaller WebP copies.",
                 "Slow scripts: remove plugins and widgets the page doesn't need.", "Run the speed test again."],
    "speed_low": ["Open the Speed tab and look at the biggest wins for this page.", "Large pictures: upload smaller WebP copies.",
                  "Slow scripts: remove plugins and widgets the page doesn't need.", "Run the speed test again."],
    "noindex_in_sitemap": ["This page is hidden from Google, but the sitemap lists it. Decide which one is right.",
                           "If customers should find it, press Show it on Google.", "If it's private or a thank-you page, press Take it out of the sitemap."],
    "robots_changed": ["Open robots.txt on the site (add /robots.txt to its address).", "Look at the Disallow lines. None should block a page customers need.",
                       "If one does, remove it in the SEO plugin. If all is well there's nothing to do, and this goes away by itself."],
    "google_soft_404": ["Open the page. Google thinks it's empty.", "If it should exist, add real content.",
                        "If not, unpublish it in WordPress, then use Fix it yourself to redirect it to the closest page."],
    "google_canonical_differs": ["Open both pages. Google thinks they're the same.", "If both are needed, make this one clearly different.",
                                 "If not, unpublish one and redirect it to the other."],
    "canonical_elsewhere": ["This page tells Google another page is the main one.", "If that's on purpose, there's nothing to do.",
                            "If this page should show up by itself, press Make this the main page."],
    "phone_not_in_text": ["Open the homepage in the page builder.", "Type the phone number as normal text, for example in the footer. A picture or button isn't enough.",
                          "Use the same number as the Google listing."],
    "address_not_in_text": ["Open the homepage in the page builder.", "Type the street address as normal text, for example in the footer.",
                            "Write it the same way as on the Google listing. Skip this if the business has no public address."],
    "ssl_invalid": ["Do this today: visitors see a security warning.", "Log in to the host and renew the site's SSL certificate.", "Open the site and check that the warning is gone."],
    "ssl_expiring": ["Log in to the host and open the site's SSL settings.", "Check that automatic renewal is on, or renew it now."],
    "fetch_failed": ["Open the page yourself.", "If it doesn't load, check the hosting.",
                     "If it loads for you, a firewall is blocking Query Rocket. Set the site to be checked through the plugin on its WordPress tab."],
    "http_error": ["Open the page. The server gives an error instead of the page.", "Turn off the plugin that was updated last and try again.",
                   "If it still fails, ask the host for the error log."],
    "not_indexed": ["Google read this page and chose not to show it.", "Add something useful that your other pages don't have: prices, photos of real work, answers to questions.",
                    "Link to it from a page that gets visitors."],
}
# Two right answers: a person picks one, and Query Rocket does it. (what it does, words on the button)
CHOICES = {
    "noindex_in_sitemap": [(Fix.INDEX, "Show it on Google"), (Fix.SITEMAP_OUT, "Take it out of the sitemap")],
    "canonical_elsewhere": [(Fix.CANONICAL, "Make this the main page")],
}
OTHER_STEPS = ["Open the page and decide what it needs."]

def kind_for(issue, clicked=()):
    """The kind of fix Query Rocket can write for an issue, or None when it takes a person."""
    page = issue.page
    if issue.code == "http_error":
        if not page or page.status_code not in (404, 410) or page.path == "/":
            return None
        return Fix.SITEMAP_OUT if page.in_sitemap and not page.inbound_link_count and page.url not in clicked else Fix.REDIRECT
    if issue.code == "not_indexed":
        cov = (page.index_coverage or "").lower() if page else ""
        return Fix.INTERNAL_LINK if ("unknown" in cov or "discovered" in cov) and page.path != "/" else None
    kind = KIND.get(issue.code)
    return None if kind in Fix.TECHNICAL and page and not technical.possible(page, kind) else kind


def _targets(issue):
    """The separate things one issue covers: a page can have six images without a description."""
    if issue.code == "img_alt_missing":
        return [s[:1000] for s in issue.page.images_missing_alt if s != "(no src)"]
    if issue.code in ("links_broken", "links_redirect"):
        return [x.strip()[:1000] for x in issue.detail.splitlines() if x.strip().startswith(("http", "/"))]
    return [""]


def _judge(fix, now):
    if fix.status == Fix.PROPOSED:
        return WAITING, "Waiting for your approval."
    if fix.status in (Fix.APPROVED, Fix.APPLYING):
        return LIVE, "Approved and on its way to the site."
    if fix.status == Fix.APPLIED:
        return LIVE, "Saved on the site, not visible on the page yet."
    if fix.status == Fix.VERIFIED:
        return LIVE, "Live. The issue clears at the next crawl."
    if fix.status == Fix.FAILED:
        return DRAFT_FAILED, fix.error or "The site didn't take the change."
    if fix.status == Fix.REJECTED:
        if fix.decided_by == "checks" and not fix.new_value:
            return PERSON, fix.reviewer_notes  # nothing suitable to write
        if fix.decided_by in ("checks", "reviewer"):
            return DRAFT_FAILED, (fix.reviewer_notes or "It didn't pass the checks.").splitlines()[0]
        return YOU_SAID_NO, fix.reject_reason or "Edit it, or approve it from the Rejected tab."
    return None  # rolled back or replaced: treat as not written


def _key(kind, page_id, target):
    """What a fix is about. A link to a page can sit on any page, and one image's description covers every page showing it."""
    return (kind, "" if kind in (Fix.INTERNAL_LINK, Fix.ALT) else page_id, target)


def explain(site, issues=None):
    """Every issue with .state, .state_label, .state_note and .fix (the fix to open, if there is one)."""
    from .connector import _plugin_at_least
    from .fixer import NO_AI, SKIP_TYPES, changed_by_human
    now = timezone.now()
    issues = list(site.issues.select_related("page")) if issues is None else list(issues)
    recent = now - timedelta(days=30)
    latest = defaultdict(list)
    for f in site.fixes.order_by("created_at"):
        if f.status in Fix.OPEN or (f.applied_at or f.decided_at or f.created_at) >= recent:
            latest[_key(f.kind, f.page_id, f.target)].append(f)
    clicked = set(PageDaily.objects.filter(site=site, clicks__gt=0).values_list("url", flat=True).distinct())
    ai_on = ai.ai_enabled()
    connected = getattr(site, "connector", None)
    for i in issues:
        i.fix, i.setup, i.choices, i.steps, page, kind = None, "", [], BY_HAND.get(i.code, OTHER_STEPS), i.page, kind_for(i, clicked)
        if page and not kind and i.code in CHOICES:
            made = [(f, _judge(f, now)) for k, _ in CHOICES[i.code] for f in latest.get(_key(k, page.id, ""), [])]
            made = [(f, v) for f, v in made if v and v[0] == LIVE]
            if made:
                i.fix, (i.state, i.state_note) = made[-1]
            else:
                i.state, i.state_note = PERSON, i.steps[0]
                i.choices = [(k, label) for k, label in CHOICES[i.code] if can_do(site, page, k)]
        elif not page or not kind:
            i.state, i.state_note = PERSON, i.steps[0]
        else:
            found, missing = [], 0
            for t in _targets(i):
                key = _key(kind, page.id, page.url[:1000] if kind == Fix.INTERNAL_LINK else t)
                verdicts = [(f, _judge(f, now)) for f in latest.get(key, [])]
                verdicts = [(f, v) for f, v in verdicts if v]
                if verdicts:
                    found.append(verdicts[-1])
                else:
                    missing += 1
            if found:
                f, (state, note) = min(found, key=lambda x: ORDER.index(x[1][0]))
                i.fix, i.state, i.state_note = f, state, note
                if state == PERSON:
                    i.steps = [note]
                if len(found) + missing > 1:
                    same = sum(1 for _, v in found if v[0] == state)
                    i.state_note = f"{same} of {len(found) + missing}: {note}"
            elif page.pinned:
                i.state, i.state_note = LEFT, "This page is pinned, so Query Rocket doesn't change it."
            elif page.page_type in SKIP_TYPES and kind in (Fix.TITLE, Fix.META, Fix.ALT, Fix.INTERNAL_LINK):
                i.state, i.state_note = LEFT, "Policy, cart and account pages are left alone. They aren't meant to rank."
            elif kind == Fix.SCHEMA and not site.profile_confirmed:
                i.state, i.state_note, i.setup = SETUP, "Confirm the business profile first. Then Query Rocket writes this.", "profile"
            elif kind in Fix.TECHNICAL and not _plugin_at_least(site, technical.PLUGIN):
                i.state, i.setup = SETUP, "plugin"
                i.state_note = (f"In WordPress, open Plugins and update Query Rocket Connector to {technical.PLUGIN} or newer. Then press Find new fixes here."
                                if connected and connected.is_connected else "Connect this site's WordPress first. Then Query Rocket can fix this.")
            elif kind == Fix.CANONICAL and not page.wp_object.startswith(("post:", "term:")):
                if connected and connected.is_connected:
                    i.state, i.steps = PERSON, ["Query Rocket can't edit this kind of page.", "Open it in the SEO plugin and set the canonical to the page's own address."]
                    i.state_note = i.steps[0]
                else:
                    i.state, i.state_note, i.setup = SETUP, "Connect this site's WordPress first. Then Query Rocket can fix this.", "plugin"
            elif kind == Fix.REDIRECT and not page.inbound_link_count and page.url not in clicked:
                i.state, i.state_note = LEFT, "Nothing links here and nobody visits, so it can stay missing."
            elif not ai_on and kind not in NO_AI:
                i.state, i.state_note, i.setup = SETUP, "Writing this fix needs the AI key in Master setup.", "ai"
            elif kind in (Fix.TITLE, Fix.META) and changed_by_human(page) and (page.title if kind == Fix.TITLE else page.meta_description).strip():
                until = timezone.localtime(page.wp_modified_at + timedelta(days=14))
                i.state, i.state_note = HELD, f"Someone edited this page recently, so it's left alone until {until:%b %-d}. Press Find new fixes to do it now."
            else:
                i.state, i.state_note = NEXT, "It gets one at the next run. Press Find new fixes to do it now."
        i.state_label = LABELS[i.state]
    return issues


def can_do(site, page, kind):
    """Whether the plugin on this site can make this change to this page."""
    from .connector import PLUGIN_13, _plugin_at_least
    if not _plugin_at_least(site, technical.PLUGIN if kind in Fix.NEEDS_PLUGIN_19 else PLUGIN_13):
        return False
    return kind in Fix.TECHNICAL or page.wp_object.startswith(("post:", "term:"))


def to_do(issues):
    """The "Need to fix" list: issues a person has to settle, ones with the same answer together, worst first."""
    out = {}
    for i in issues:
        if i.state in BY_PERSON:
            steps = i.steps if i.state == PERSON else [i.state_note]
            g = out.setdefault((i.code if i.state == PERSON else "", tuple(steps), i.setup), {"code": i.code, "setup": i.setup, "steps": steps, "severity": i.severity, "issues": [], "titles": []})
            g["issues"].append(i)
            if i.code not in [c for c, _ in g["titles"]]:
                g["titles"].append((i.code, i.title))
            g["severity"] = min(g["severity"], i.severity, key=Issue.SEVERITY_ORDER.get)
    return sorted(out.values(), key=lambda g: (Issue.SEVERITY_ORDER[g["severity"]], -len(g["issues"])))
