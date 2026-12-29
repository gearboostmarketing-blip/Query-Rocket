"""What is happening with every issue: is a fix waiting, live, blocked, or is it a job for a person?

Query Rocket used to list issues and fixes separately, so an issue without a fix looked like a fault. Every issue now
gets one plain answer here, and the Fixes and Site audit pages show it."""
from collections import defaultdict
from datetime import timedelta

from django.utils import timezone

from . import ai
from .models import Fix, Issue, PageDaily

WAITING, LIVE, NEXT, DRAFT_FAILED, YOU_SAID_NO, HELD, SETUP, PERSON, LEFT = (
    "waiting", "live", "next", "failed", "no", "held", "setup", "person", "left")
LABELS = {WAITING: "Fix ready", LIVE: "Fixed, waiting for the next crawl", NEXT: "Fix not written yet", DRAFT_FAILED: "Draft didn't pass",
          YOU_SAID_NO: "You rejected the fix", HELD: "On hold", SETUP: "Needs a setting", PERSON: "Needs a person", LEFT: "Left alone"}
# Shown in this order: what someone can act on first.
ORDER = [WAITING, DRAFT_FAILED, SETUP, PERSON, HELD, NEXT, YOU_SAID_NO, LIVE, LEFT]

KIND = {"title_missing": Fix.TITLE, "title_too_wide": Fix.TITLE, "title_duplicate": Fix.TITLE, "title_short": Fix.TITLE,
        "meta_missing": Fix.META, "meta_too_wide": Fix.META, "meta_duplicate": Fix.META, "img_alt_missing": Fix.ALT,
        "links_broken": Fix.LINK, "links_redirect": Fix.REDIRECTED_LINK, "local_schema_missing": Fix.SCHEMA,
        "canonical_broken": Fix.CANONICAL, "canonical_to_noindex": Fix.CANONICAL, "orphan": Fix.INTERNAL_LINK}

# Issues no safe automatic change exists for, and what to do about each one.
BY_HAND = {
    "thin_content": "Write more on the page: what it is, who it's for, prices, common questions.",
    "h1_missing": "Add one main heading to the page in the page builder.",
    "h1_multiple": "Nothing urgent. Keep one main heading if you're editing the page anyway.",
    "slow_response": "A hosting or caching job. Check the server and the cache plugin.",
    "cwv_poor": "A developer job. The Speed tab lists what slows the page down.",
    "speed_low": "A developer job. The Speed tab lists what slows the page down.",
    "noindex_in_sitemap": "Decide: should Google show this page? Then remove the noindex, or take it out of the sitemap.",
    "robots_blocked_in_sitemap": "Decide: allow the page in robots.txt, or take it out of the sitemap.",
    "robots_changed": "Open robots.txt and make sure nothing important is blocked.",
    "redirect_in_sitemap": "Refresh the sitemap in the SEO plugin so it lists the final address.",
    "google_soft_404": "Add real content, or redirect the page to one that has it.",
    "google_canonical_differs": "The pages are too alike. Make this one clearly different, or merge them.",
    "canonical_elsewhere": "Fine if it was on purpose. If not, change the canonical in the SEO plugin.",
    "canonical_missing": "The SEO plugin normally adds this. Check that it's active for this page type.",
    "schema_invalid": "Find the plugin or code block that adds this structured data and fix it there.",
    "mixed_content": "Change the listed addresses from http to https in the page builder.",
    "phone_not_in_text": "Type the phone number as text on the homepage.",
    "address_not_in_text": "Type the street address as text on the homepage.",
    "llms_missing": "Optional. AIEO can write this file.",
    "ai_bots_blocked": "Fine if it's on purpose. Otherwise change robots.txt.",
    "ssl_invalid": "Renew the certificate at the host today.",
    "ssl_expiring": "Check at the host that it renews by itself.",
    "fetch_failed": "Open the page. If it loads, a firewall or security plugin may be blocking Query Rocket.",
}


def kind_for(issue):
    """The kind of fix Query Rocket can write for an issue, or None when it takes a person."""
    page = issue.page
    if issue.code == "http_error":
        return Fix.REDIRECT if page and page.status_code in (404, 410) and page.path != "/" else None
    if issue.code == "not_indexed":
        cov = (page.index_coverage or "").lower() if page else ""
        return Fix.INTERNAL_LINK if ("unknown" in cov or "discovered" in cov) and page.path != "/" else None
    return KIND.get(issue.code)


def _by_hand(issue):
    if issue.code == "http_error":
        return "The server gave an error instead of the page. Open it and check hosting and plugins."
    if issue.code == "not_indexed":
        return "Google read it and passed. Add more that's useful and different from your other pages."
    return BY_HAND.get(issue.code, "Look at the page and decide what it needs.")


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
        if fix.decided_by in ("checks", "reviewer"):
            return DRAFT_FAILED, (fix.reviewer_notes or "It didn't pass the checks.").splitlines()[0]
        return YOU_SAID_NO, fix.reject_reason or "Edit it, or approve it from the Rejected tab."
    return None  # rolled back or replaced: treat as not written


def _key(kind, page_id, target):
    """What a fix is about. A link to a page can sit on any page, and one image's description covers every page showing it."""
    return (kind, "" if kind in (Fix.INTERNAL_LINK, Fix.ALT) else page_id, target)


def explain(site, issues=None):
    """Every issue with .state, .state_label, .state_note and .fix (the fix to open, if there is one)."""
    from .fixer import SKIP_TYPES, changed_by_human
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
        i.fix, page, kind = None, i.page, kind_for(i)
        if not page or not kind:
            i.state, i.state_note = PERSON, _by_hand(i)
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
                if len(found) + missing > 1:
                    same = sum(1 for _, v in found if v[0] == state)
                    i.state_note = f"{same} of {len(found) + missing}: {note}"
            elif page.pinned:
                i.state, i.state_note = LEFT, "This page is pinned, so Query Rocket doesn't change it."
            elif page.page_type in SKIP_TYPES and kind in (Fix.TITLE, Fix.META, Fix.ALT, Fix.INTERNAL_LINK):
                i.state, i.state_note = LEFT, "Policy, cart and account pages are left alone. They aren't meant to rank."
            elif kind == Fix.SCHEMA and not site.profile_confirmed:
                i.state, i.state_note = SETUP, "Confirm the business profile on the Overview tab first."
            elif kind == Fix.CANONICAL and not page.wp_object.startswith(("post:", "term:")):
                i.state, i.state_note = (SETUP, "Connect WordPress so Query Rocket can change this.") if not (connected and connected.is_connected) else (
                    PERSON, "Query Rocket can't edit this kind of page. Change the canonical in the SEO plugin.")
            elif kind == Fix.REDIRECT and not page.inbound_link_count and page.url not in clicked:
                i.state, i.state_note = (PERSON, "Nothing links here, but the sitemap still lists it. Refresh the sitemap in the SEO plugin.") if page.in_sitemap else (
                    LEFT, "Nothing links here and nobody visits, so it can stay missing.")
            elif not ai_on and kind not in (Fix.REDIRECTED_LINK, Fix.CANONICAL):
                i.state, i.state_note = SETUP, "Writing this fix needs the AI key in Master setup."
            elif kind in (Fix.TITLE, Fix.META) and changed_by_human(page) and (page.title if kind == Fix.TITLE else page.meta_description).strip():
                until = timezone.localtime(page.wp_modified_at + timedelta(days=14))
                i.state, i.state_note = HELD, f"Someone edited this page recently, so it's left alone until {until:%b %-d}. Press Find new fixes to do it now."
            else:
                i.state, i.state_note = NEXT, "It gets one at the next run. Press Find new fixes to do it now."
        i.state_label = LABELS[i.state]
    return issues


def summary(issues):
    """[(state, label, how many)] in the order shown, for explained issues."""
    n = defaultdict(int)
    for i in issues:
        n[i.state] += 1
    return [{"key": s, "label": LABELS[s], "n": n[s]} for s in ORDER if n[s]]


def groups(issues):
    """Issues without a fix ready or live, grouped so ten pages with the same answer are one row."""
    out = {}
    for i in issues:
        if i.state in (WAITING, LIVE):
            continue
        g = out.setdefault((i.state, i.code, i.state_note if i.state != DRAFT_FAILED else ""), {
            "state": i.state, "label": i.state_label, "code": i.code, "title": i.title, "note": i.state_note,
            "severity": i.severity, "pages": []})
        g["pages"].append(i)
    return sorted(out.values(), key=lambda g: (ORDER.index(g["state"]), Issue.SEVERITY_ORDER[g["severity"]], -len(g["pages"])))
