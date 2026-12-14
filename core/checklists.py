"""Monthly technical SEO checklists, one per client site.

Each month's list is copied from the agency template. Items with an automatic check are judged from Query Rocket's
own data: on sites with autopilot on they tick themselves, elsewhere they show "Looks done" for a person to confirm.
"""
from datetime import date, timedelta

from django.db import transaction
from django.utils import timezone

from .models import (TIER_RANK, ChecklistEntry, ChecklistTemplateItem, Fix, Issue, SiteChecklist)


def tiers_for(tier):
    """Tiers whose items a site on `tier` gets: Growth includes Essentials, Authority includes both."""
    rank = TIER_RANK.get(tier or "essentials", 1)
    return [t for t, r in TIER_RANK.items() if r <= rank]


def _entry(cl, t, assignee_id=None):
    return ChecklistEntry(checklist=cl, template=t, title=t.title, help=t.help, category=t.category, tier=t.tier,
                          auto_check=t.auto_check, link=t.link, order=t.order, assignee_id=assignee_id or t.default_assignee_id)

KEY_TYPES = ("home", "service", "location", "service_location")

# Tasks about the business rather than one website. A client with several sites does these once, on its main site.
BUSINESS_WIDE = ("local", "offpage", "content", "reporting")


def template_items(site, tiers):
    """Template lines a site's monthly list takes: its tier's, minus business-wide ones on a client's other sites."""
    qs = ChecklistTemplateItem.objects.filter(active=True, tier__in=tiers)
    return qs if site.is_client_main else qs.exclude(category__in=BUSINESS_WIDE)


def month_start(d=None):
    d = d or timezone.localdate()
    return date(d.year, d.month, 1)


def for_month(site, month=None, create=True):
    """This site's list for the month, created from the template (carrying over last month's assignees) if new."""
    month = month or month_start()
    cl = SiteChecklist.objects.filter(site=site, month=month).first()
    if cl or not create:
        return cl
    with transaction.atomic():
        cl, made = SiteChecklist.objects.get_or_create(site=site, month=month, defaults={"tier": site.seo_tier})
        if made:
            prev = SiteChecklist.objects.filter(site=site, month__lt=month).first()
            carried = {e.template_id: e.assignee_id for e in prev.entries.all()} if prev else {}
            ChecklistEntry.objects.bulk_create([
                _entry(cl, t, carried.get(t.id))
                for t in template_items(site, tiers_for(site.seo_tier))])
    return cl


def sync_tier(site):
    """After a site's tier changes, bring this month's list in line: add the new tier's tasks, drop open ones it no longer
    includes. Ticked tasks stay as a record of work done."""
    cl = for_month(site)
    keep = set(tiers_for(site.seo_tier))
    cl.entries.filter(done_at=None).exclude(tier__in=keep).delete()
    if not site.is_client_main:
        cl.entries.filter(done_at=None, category__in=BUSINESS_WIDE).delete()
    have = set(cl.entries.values_list("template_id", flat=True))
    ChecklistEntry.objects.bulk_create([_entry(cl, t) for t in template_items(site, keep).exclude(id__in=have)])
    cl.tier = site.seo_tier
    cl.save(update_fields=["tier"])
    return cl


def add_template_item_to_current(item):
    """A new template line also joins this month's open lists, so you don't wait a month to use it."""
    month = month_start()
    for cl in SiteChecklist.objects.filter(month=month).select_related("site"):
        if item.category in BUSINESS_WIDE and not cl.site.is_client_main:
            continue
        if item.tier in tiers_for(cl.site.seo_tier) and not cl.entries.filter(template=item).exists():
            _entry(cl, item).save()


# ---------------------------------------------------------------- automatic checks

def _codes(site):
    return set(site.issues.values_list("code", flat=True))


def evaluate(site, month):
    """{auto_check key: (passed, why)} for this site, judged now."""
    start = timezone.make_aware(timezone.datetime(month.year, month.month, 1))
    codes = _codes(site)
    crit = site.issues.filter(severity=Issue.CRITICAL).count()
    crawled = bool(site.last_crawled_at and site.last_crawled_at >= start)
    pages = site.pages.all()
    out = {
        "crawled": (crawled, "Crawled this month" if crawled else "Not crawled yet this month"),
        "no_critical": (crawled and crit == 0, f"{crit} critical issue{'s' if crit != 1 else ''}" if crit else "No critical issues"),
        "broken_links": (crawled and not codes & {"links_broken", "http_error"}, "Broken links or error pages remain"
                         if codes & {"links_broken", "http_error"} else "None found"),
        "sitemap": (crawled and not codes & {"redirect_in_sitemap", "noindex_in_sitemap", "robots_blocked_in_sitemap"},
                    "Sitemap has redirects, noindex or blocked pages" if codes & {"redirect_in_sitemap", "noindex_in_sitemap", "robots_blocked_in_sitemap"} else "Clean"),
        "canonicals": (crawled and not codes & {"canonical_broken", "canonical_to_noindex", "google_canonical_differs"},
                       "Canonical problems remain" if codes & {"canonical_broken", "canonical_to_noindex", "google_canonical_differs"} else "Healthy"),
        "titles_meta": (crawled and not codes & {"title_missing", "title_duplicate", "meta_missing", "meta_duplicate"},
                        "Missing or duplicate titles or descriptions" if codes & {"title_missing", "title_duplicate", "meta_missing", "meta_duplicate"} else "All set"),
        "alt_text": (crawled and "img_alt_missing" not in codes, "Images still missing alt text" if "img_alt_missing" in codes else "All images described"),
        "orphans": (crawled and "orphan" not in codes, "Orphan pages remain" if "orphan" in codes else "None"),
        "schema": (crawled and not codes & {"schema_invalid", "local_schema_missing"},
                   "Structured data needs work" if codes & {"schema_invalid", "local_schema_missing"} else "Valid"),
    }
    asked = pages.filter(index_checked_at__gte=start)
    key_out = asked.filter(page_type__in=KEY_TYPES).exclude(index_verdict="PASS").count()
    out["indexing"] = (asked.exists() and key_out == 0,
                       "Not checked this month" if not asked.exists() else (f"{key_out} key page{'s' if key_out != 1 else ''} not indexed" if key_out else "Key pages indexed"))
    tested = pages.filter(psi_checked_at__gte=start).exists()
    out["speed"] = (tested, "Tested this month" if tested else "Not tested this month")
    stale = site.fixes.filter(status=Fix.PROPOSED, created_at__lt=timezone.now() - timedelta(days=7)).count()
    out["fixes_reviewed"] = (stale == 0, f"{stale} fix{'es' if stale != 1 else ''} waiting over a week" if stale else "Nothing waiting long")
    conn = getattr(site, "connector", None)
    from .connector import PLUGIN_13, _plugin_at_least
    connected = bool(conn and conn.is_connected)
    current = connected and _plugin_at_least(site, PLUGIN_13)
    out["plugin"] = (current, "Connected, latest version" if current else ("Update the plugin" if connected else "Not connected"))
    link = getattr(site, "google", None)
    synced = bool(link and link.last_synced_at and link.last_synced_at >= timezone.now() - timedelta(days=7) and not link.last_error)
    out["google_sync"] = (synced, "Synced this week" if synced else ("Not linked" if not link else "Hasn't synced this week"))

    # Site-wide technical facts, read after each crawl.
    tech = site.tech or {}
    if tech and crawled:
        changed = tech.get("robots_changed_at") or ""
        recent = changed and changed >= (timezone.now() - timedelta(days=35)).isoformat()
        out["robots"] = (not recent, "Changed recently: check it" if recent else "Unchanged")
        days = tech.get("ssl_days")
        mixed = site.pages.exclude(mixed_content=[]).count()
        ok = days is not None and days >= 14 and not mixed
        out["ssl"] = (ok, "Valid, no mixed content" if ok else ("Certificate needs attention" if days is None or days < 14 else f"{mixed} page{'s' if mixed != 1 else ''} with mixed content"))
        out["llms"] = (bool(tech.get("llms_txt")), "In place" if tech.get("llms_txt") else "Not found")
        blocked = tech.get("ai_bots_blocked") or []
        out["ai_crawlers"] = (not blocked, "None blocked" if not blocked else "Blocks " + ", ".join(blocked[:3]) + (" and more" if len(blocked) > 3 else "") + ": on purpose?")
        facts = (not tech.get("has_phone") or tech.get("phone_in_text")) and (not tech.get("has_address") or tech.get("address_in_text"))
        out["core_facts"] = (bool(facts), "Phone and address readable" if facts else "Phone or address missing from the homepage text")

    # Ranking flags: Query Rocket prepares the list, a person reviews it. Never ticks itself.
    from . import rankings
    r = rankings.flags(site)
    if r["has_data"]:
        out["rank_drops"] = (None, f"{len(r['drops'])} page{'s' if len(r['drops']) != 1 else ''} dropped 5+ positions" if r["drops"] else "No big drops")
        out["striking"] = (None, f"{len(r['striking'])} search{'es' if len(r['striking']) != 1 else ''} at positions 8 to 15" if r["striking"] else "None right now")
        out["ctr"] = (None, f"{len(r['ctr'])} search{'es' if len(r['ctr']) != 1 else ''} getting fewer clicks than expected" if r["ctr"] else "No outliers")

    # The monthly report covers last month, written early this month.
    from .models import MonthlyReport
    prev_month = (month - timedelta(days=1)).replace(day=1)
    rep = MonthlyReport.objects.filter(site=site, month=prev_month).first()
    out["report_ready"] = (bool(rep and rep.summary.strip()), "Written" if rep and rep.summary.strip() else "Not written yet")
    qa = bool(rep and rep.status in (MonthlyReport.APPROVED, MonthlyReport.SENT))
    out["report_qa"] = (qa, ("Sent" if rep.status == MonthlyReport.SENT else "Approved") if qa else "Waiting for a check")
    return out


def link_for(site, key):
    """Where a task is done: a Query Rocket screen, the live site, or the right Search Console report."""
    from urllib.parse import quote

    from django.urls import reverse
    internal = {"overview": "site_detail", "fixes": "site_fixes", "issues": "site_issues", "rankings": "site_rankings",
                "google": "site_google", "map": "site_local", "ai": "site_ai", "connect": "site_connect",
                "report": "site_report"}
    if key in internal:
        return reverse(internal[key], args=[site.id])
    if key == "results":
        return reverse("results") + f"?site={site.id}"
    if key == "site":
        return site.url
    if key == "wp_updates":
        return site.url.rstrip("/") + "/wp-admin/update-core.php"
    if key == "gbp":
        return "https://business.google.com/locations"
    if key.startswith("gsc_"):
        link = getattr(site, "google", None)
        prop = link.gsc_property if link and link.gsc_property else ""
        page = {"gsc_pages": "index", "gsc_manual": "manual-actions", "gsc_sitemaps": "sitemaps", "gsc_cwv": "core-web-vitals",
                "gsc_performance": "performance/search-analytics", "gsc_links": "links"}[key]
        return f"https://search.google.com/search-console/{page}" + (f"?resource_id={quote(prop, safe='')}" if prop else "")
    return ""


def refresh(site, cl):
    """Apply automatic checks: tick on autopilot sites, otherwise just report. Returns {entry_id: (passed, why)}."""
    if cl.month != month_start():
        return {}  # past months are a record; leave them alone
    results = evaluate(site, cl.month)
    ap = getattr(site, "autopilot", None)
    auto = bool(ap and ap.enabled)
    status = {}
    for e in cl.entries.all():
        if not e.auto_check or e.auto_check not in results:
            continue
        passed, why = results[e.auto_check]
        status[e.id] = (passed, why)
        if auto and passed is True and not e.done_at:
            e.done_at, e.done_auto, e.done_by = timezone.now(), True, None
            e.save(update_fields=["done_at", "done_auto", "done_by"])
    return status


def progress(cl):
    return combined_progress([cl])


def combined_progress(lists):
    total = sum(cl.entries.count() for cl in lists if cl)
    done = sum(cl.entries.exclude(done_at=None).count() for cl in lists if cl)
    return {"total": total, "done": done, "pct": round(100 * done / total) if total else 0}
