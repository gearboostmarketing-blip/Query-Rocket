"""The areas of the platform (SEO, Local, CRM, Email...) and who sees which.

An area shows for a client when three things are true:
  1. it's built (the code is deployed),
  2. it's live on this server (an owner turned it on under Clients → Areas, after deploying it), and
  3. the client's plan includes it (ticked on the Clients page).

SEO is always on. Areas that aren't built yet are listed here so the Clients page can show what's coming,
but they never appear in a client's tabs until all three are true.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Area:
    key: str
    label: str        # what the tab says: plain words
    product: str      # the Rocket name used in pricing and marketing
    built: bool
    blurb: str


AREAS = [
    Area("seo", "SEO", "Query Rocket", True, "Crawls, fixes, rankings, Google data, AI visibility"),
    Area("local", "Local", "Local Rocket", True, "Map pack, Google Business Profile, reviews"),
    Area("data", "Data", "Data Rocket", True, "First-party visitor data, attribution, reports"),
    Area("crm", "CRM", "Lead Rocket", True, "Leads, calls, contacts, pipeline"),
    Area("content", "Content", "Copy Rocket", True, "Content plans, templates, drafts, lead magnets"),
    Area("email", "Email", "Mail Rocket", True, "Email builder, campaigns, automations"),
    Area("social", "Social", "Post Rocket", True, "GBP, Facebook, Instagram and LinkedIn posts"),
    Area("success", "Client success", "Success Rocket", True, "Client health, snapshots, touchpoints, requests"),
]
BY_KEY = {a.key: a for a in AREAS}
ALWAYS_ON = {"seo"}
DEFAULT_CLIENT_AREAS = ["seo", "local"]
DEFAULT_LIVE = ["seo", "local"]
# Areas that are about how we look after clients rather than what a client buys: every client has them
# once they're live, so they aren't ticked on client plans.
AGENCY_AREAS = {"success"}
# Put away in January 2027: not in the menu, on clients or in checklists, and their scheduled jobs don't run. Nothing was
# deleted, public links (unsubscribe, shared updates) still work, and SHOW_RETIRED_AREAS=true in .env brings them back.
RETIRED = {"content", "social", "email", "success"}


def in_use(key):
    from django.conf import settings
    return key not in RETIRED or settings.SHOW_RETIRED_AREAS


def shown_areas():
    return [a for a in AREAS if in_use(a.key)]


def default_client_areas():
    return list(DEFAULT_CLIENT_AREAS)


def default_live():
    return list(DEFAULT_LIVE)


def live_keys():
    """Areas switched on for this server. Built areas only; SEO always."""
    from .models import AppSettings
    try:
        live = set(AppSettings.load().areas_live or [])
    except Exception:  # before migrate
        live = set(DEFAULT_LIVE)
    return {a.key for a in shown_areas() if a.built and (a.key in live or a.key in ALWAYS_ON)}


def client_keys(client, live=None):
    """Areas this client sees, in display order."""
    live = live_keys() if live is None else live
    chosen = (set(getattr(client, "areas", None) or DEFAULT_CLIENT_AREAS) | ALWAYS_ON if client else set(ALWAYS_ON) | {"local"}) | AGENCY_AREAS
    return [a.key for a in AREAS if a.key in live and a.key in chosen]


def clean_selection(keys):
    """Validate a list of area keys from a form: known keys only, SEO always included, in display order."""
    wanted = set(keys or []) | ALWAYS_ON
    return [a.key for a in AREAS if a.key in wanted]


# Which area each page belongs to (by URL name). Pages not listed belong to SEO.
PAGE_AREA = {
    "site_local": "local",
}

# Sub-tabs of each area on a site page: (url name, label, staff only, extra url names that light it up)
SUBTABS = {
    "seo": [
        ("site_detail", "Overview", False, ("profile_edit",)),
        ("site_fixes", "Fixes", False, ()),
        ("site_keywords", "Keywords", False, ()),
        ("site_report", "Report", False, ("site_rankings",)),
        ("site_issues", "Site audit", False, ("page_detail",)),
        ("site_links", "Links", False, ()),
        ("site_speed", "Speed", False, ()),
        ("site_ai", "AI answers", False, ()),
        ("site_checklist", "Checklist", False, ()),
        ("aieo:page", "AIEO", False, ()),
        ("site_google", "Google", True, ()),
        ("site_autopilot", "Autopilot", True, ()),
        ("site_connect", "WordPress", True, ()),
    ],
    "local": [
        ("site_local", "Map pack", False, ()),
        ("local:reviews", "Reviews", False, ()),
        ("local:requests", "Review requests", False, ()),
        ("local:listings", "Listings", False, ()),
        ("local:profile", "Google profile", False, ()),
        ("site_checklist", "Checklist", False, ()),
    ],
    "data": [
        ("data:dashboard", "Dashboard", False, ()),
        ("data:overview", "Website", False, ()),
        ("data:people", "People", False, ("data:person",)),
        ("data:reports", "Client reports", False, ("data:report",)),
        ("data:setup", "Setup", True, ()),
        ("site_checklist", "Checklist", False, ()),
    ],
    "content": [
        ("content:calendar", "Calendar", False, ("content:item",)),
        ("content:meetings", "Meetings", False, ()),
        ("site_checklist", "Checklist", False, ()),
    ],
    "social": [
        ("social:calendar", "Calendar", False, ()),
        ("social:queue", "Posts", False, ()),
        ("social:accounts", "Accounts", False, ()),
        ("site_checklist", "Checklist", False, ()),
    ],
    "success": [
        ("success:client", "Overview", False, ()),
        ("success:talk", "Conversations", False, ()),
        ("success:client_calendar", "Calendar", False, ()),
        ("success:snapshots", "Share an update", False, ()),
        ("site_checklist", "Checklist", False, ()),
    ],
    "email": [
        ("email:home", "Overview", False, ("email:campaign",)),
        ("email:automations", "Automations", False, ("email:automation",)),
        ("email:subscribers", "Subscribers", False, ()),
        ("email:setup", "Setup", True, ()),
        ("site_checklist", "Checklist", False, ()),
    ],
    "crm": [
        ("crm:pipeline", "Board", False, ("crm:lead",)),
        ("crm:today", "Today", False, ()),
        ("crm:contacts", "Contacts", False, ()),
        ("crm:calls", "Calls", False, ()),
        ("crm:inbox", "Inbox", False, ()),
        ("crm:bookings", "Bookings", False, ()),
        ("crm:forms", "Forms", False, ("crm:form", "crm:form_entries")),
        ("crm:automations", "Automations", False, ("crm:automation",)),
        ("crm:website", "On the website", False, ()),
        ("crm:setup", "Setup", True, ()),
        ("site_checklist", "Checklist", False, ()),
    ],
}
# Every area that's built gets its own monthly checklist tab too (site_checklist?area=<key>).
CHECKLIST_PAGE = "site_checklist"

# Where an area's tab goes on a site.
AREA_HOME = {"seo": "site_detail", "local": "site_local", "data": "data:dashboard", "crm": "crm:pipeline", "content": "content:calendar", "email": "email:home", "social": "social:calendar", "success": "success:client"}


def area_of(url_name):
    return PAGE_AREA.get(url_name, "seo")


# ------------------------------------------------------------------ people

# Pages anyone signed in can open, whatever areas they have: home, account, team, settings and owner tools.
NEUTRAL_PAGES = {
    "home", "clients", "healthz", "manifest", "service_worker", "setup", "master_setup", "settings",
    "settings_test", "user_add", "user_remove", "user_edit", "user_restore", "user_delete", "invite_send",
    "invite_action", "invite_accept", "account", "learning", "lessons_find", "lesson_action", "login", "logout",
    "ops_health", "ops_health_check", "ops_security", "ops_security_action",
    # Checklists span every area; the views show and allow only the areas a person has.
    "site_checklist", "checklist_closeout", "checklist_action", "checklists_home", "checklist_template",
    # Marketing plans cover every area (staff only).
    "client_plan", "plan_templates", "plan_template_edit",
}
NEUTRAL_NAMESPACES = {"admin", "billing", "pub", "unsub", "snap", "images", "report", "widget"}


def user_keys(user):
    """Areas this person can open. Owners: every built area. Others: what they were given (default SEO + Local)."""
    if not getattr(user, "is_authenticated", False):
        return set()
    if user.is_superuser:
        return {a.key for a in shown_areas() if a.built}
    if is_client_user(user):
        return set()
    from .models import TeamAccess
    row = TeamAccess.objects.filter(user=user).only("areas").first()
    chosen = row.areas if row else DEFAULT_CLIENT_AREAS
    return {a.key for a in shown_areas() if a.key in set(chosen or [])}


def is_client_user(user):
    """People from a client's business: they only ever use the client portal."""
    if not getattr(user, "is_authenticated", False) or user.is_staff or user.is_superuser:
        return False
    cached = getattr(user, "_qr_client_access", None)
    if cached is None:
        from .models import ClientAccess
        cached = ClientAccess.objects.filter(user=user).select_related("client").first() or False
        user._qr_client_access = cached
    return bool(cached)


def client_access(user):
    return getattr(user, "_qr_client_access", None) if is_client_user(user) else None


PORTAL_OPEN = {"login", "logout", "account", "invite_accept", "manifest", "service_worker", "healthz", "password_reset"}


def page_area(match):
    """The area a resolved URL belongs to, or None for pages everyone can open.
    New area apps use their area key as the URL namespace (app_name = "crm"), so they're covered automatically."""
    if match is None:
        return None
    if match.namespace in BY_KEY:
        return match.namespace
    if match.namespace in NEUTRAL_NAMESPACES or match.url_name in NEUTRAL_PAGES or not match.url_name:
        return None
    return area_of(match.url_name)


def set_user_areas(user, keys):
    from .models import TeamAccess
    clean = [a.key for a in AREAS if a.key in set(keys or [])]
    TeamAccess.objects.update_or_create(user=user, defaults={"areas": clean})
    return clean


def checklist_area(request):
    """The area a checklist page is showing (?area=), SEO when not given or unknown."""
    a = (request.GET.get("area") or request.POST.get("area") or "seo").strip()
    return a if a in BY_KEY else "seo"
