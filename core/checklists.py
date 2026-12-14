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
                          auto_check=t.auto_check, order=t.order, assignee_id=assignee_id or t.default_assignee_id)

KEY_TYPES = ("home", "service", "location", "service_location")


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
                for t in ChecklistTemplateItem.objects.filter(active=True, tier__in=tiers_for(site.seo_tier))])
    return cl


def sync_tier(site):
    """After a site's tier changes, bring this month's list in line: add the new tier's tasks, drop open ones it no longer
    includes. Ticked tasks stay as a record of work done."""
    cl = for_month(site)
    keep = set(tiers_for(site.seo_tier))
    cl.entries.filter(done_at=None).exclude(tier__in=keep).delete()
    have = set(cl.entries.values_list("template_id", flat=True))
    ChecklistEntry.objects.bulk_create([
        _entry(cl, t) for t in ChecklistTemplateItem.objects.filter(active=True, tier__in=keep).exclude(id__in=have)])
    cl.tier = site.seo_tier
    cl.save(update_fields=["tier"])
    return cl


def add_template_item_to_current(item):
    """A new template line also joins this month's open lists, so you don't wait a month to use it."""
    month = month_start()
    for cl in SiteChecklist.objects.filter(month=month).select_related("site"):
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
    return out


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
        if auto and passed and not e.done_at:
            e.done_at, e.done_auto, e.done_by = timezone.now(), True, None
            e.save(update_fields=["done_at", "done_auto", "done_by"])
    return status


def progress(cl):
    total = cl.entries.count()
    done = cl.entries.exclude(done_at=None).count()
    return {"total": total, "done": done, "pct": round(100 * done / total) if total else 0}
