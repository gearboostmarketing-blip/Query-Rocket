"""Each area of the platform is its own workspace: its own place in the menu, its own client list, its own pages.
A marketer only sees the workspaces they were given, so an SEO specialist never wanders into Email.

The menu shows a workspace's own pages underneath it while you're in it."""
from django.urls import NoReverseMatch, reverse

from . import areas

# key -> (home url name, [(label, url name, query string)])
WORKSPACES = {
    "seo": ("dashboard", [("All sites", "dashboard", ""), ("Fix queue", "all_fixes", ""), ("Rankings", "keywords_home", ""), ("Results", "results", ""),
                          ("Google data", "google_home", ""), ("Ubersuggest", "ubersuggest_home", "")]),
    "local": ("local:home", [("All clients", "local:home", "")]),
    "content": ("content:home", [("All clients", "content:home", ""), ("Calendar", "content:calendar_all", "")]),
    "social": ("social:home", [("All clients", "social:home", ""), ("Calendar", "social:calendar_all", ""), ("Post queue", "social:queue_all", "")]),
    "email": ("email:all", [("All clients", "email:all", "")]),
    "crm": ("crm:board_all", [("Board", "crm:board_all", ""), ("Today", "crm:today_all", ""), ("Contacts", "crm:contacts_all", ""), ("Inbox", "crm:inbox_all", ""),
                              ("Bookings", "crm:bookings_all", ""), ("By client", "crm:home", "")]),
    "data": ("data:home", [("All clients", "data:home", ""), ("SEO reports", "reports_home", "")]),
    "success": ("success:home", [("All clients", "success:home", ""), ("Calendar", "success:calendar", "")]),
}
# The menu, top to bottom: (heading, areas under it)
SECTIONS = [("Get found", ("seo", "local")), ("Win work", ("crm",)), ("See results", ("data",)), ("Put away", ("content", "social", "email", "success"))]
MENU_LABELS = {"local": "Local and reviews", "crm": "Leads", "data": "Data and reports"}


ICONS = {
    "seo": '<circle cx="7" cy="7" r="4.5"/><path d="M10.5 10.5 14 14"/>',
    "local": '<path d="M8 14.5s4.5-4.2 4.5-8a4.5 4.5 0 0 0-9 0c0 3.8 4.5 8 4.5 8z"/><circle cx="8" cy="6.5" r="1.6"/>',
    "content": '<path d="M3 13.5V11l7.5-7.5 2.5 2.5L5.5 13.5z"/><path d="M9 5l2.5 2.5"/>',
    "social": '<circle cx="4" cy="8" r="2"/><circle cx="12" cy="4" r="2"/><circle cx="12" cy="12" r="2"/><path d="M5.8 7.1 10.2 4.9M5.8 8.9l4.4 2.2"/>',
    "email": '<rect x="2" y="3.5" width="12" height="9.5" rx="1.5"/><path d="M2.5 4.5 8 8.5l5.5-4"/>',
    "crm": '<circle cx="8" cy="8" r="6"/><path d="M8 4.5V8l2.5 1.5"/>',
    "data": '<path d="M2 13.5h12"/><path d="M4 11V8M8 11V4M12 11V6.5"/>',
    "success": '<path d="M8 13.8S2 10.3 2 6.2A3 3 0 0 1 8 4.6a3 3 0 0 1 6 1.6c0 4.1-6 7.6-6 7.6z"/>',
}


NAME, TAGLINE = "Query Rocket", "by GearBoost"


def app(key):
    """Everything is one app now. `key` still says which area a page is in, for its styles."""
    return {"key": key or "hq", "name": NAME, "about": TAGLINE}


def _url(name):
    try:
        return reverse(name)
    except NoReverseMatch:
        return ""


def current(request):
    """The workspace a page belongs to, or None for pages that aren't in one (home, settings…)."""
    match = getattr(request, "resolver_match", None)
    if match is None:
        return None
    if match.url_name in ("checklists_home", "site_checklist", "checklist_closeout", "checklist_action"):
        return areas.checklist_area(request)
    if match.url_name in ("home",) and not match.namespace:
        return None
    if match.url_name == "reports_home":
        return "data"
    return areas.page_area(match)


def for_user(request, live, mine):
    here = current(request)
    path = request.get_full_path()
    out = []
    for a in areas.AREAS:
        if a.key not in live or a.key not in mine or a.key not in WORKSPACES:
            continue
        home, pages = WORKSPACES[a.key]
        items = []
        for label, name, q in pages:
            href = _url(name)
            if href:
                href += q
                items.append({"label": label, "href": href, "on": here == a.key and (path == href or path.split("?")[0] == href.split("?")[0] and (not q or q in path))})
        if here == a.key and items and not any(i["on"] for i in items):
            items[0]["on"] = False
        out.append({"key": a.key, "label": MENU_LABELS.get(a.key, a.label), "href": _url(home) + "", "on": here == a.key, "items": items, "icon": ICONS[a.key]})
    return out, here


def sections(spaces, counts):
    """The areas a person has, arranged under the menu's headings. counts: {area: number waiting}"""
    by_key = {w["key"]: dict(w, count=counts.get(w["key"], 0)) for w in spaces}
    return [{"title": title, "areas": [by_key[k] for k in keys if k in by_key]} for title, keys in SECTIONS if any(k in by_key for k in keys)]


def clients_in(key, user, live, nav_clients):
    """The clients this app works on, for its own menu."""
    if key in (None, "hq"):
        return []
    home = areas.AREA_HOME.get(key)
    out = []
    for c in nav_clients:
        if not c.get("id") or key not in areas.client_keys(c["client"], live):
            continue
        try:
            href = reverse(home, args=[c["site_id"]])
        except NoReverseMatch:
            continue
        out.append({"name": c["name"], "href": href, "site_ids": c["site_ids"], "waiting": c["waiting"] if key == "seo" else 0})
    return out


def first_home(user, live):
    mine = areas.user_keys(user)
    for a in areas.AREAS:
        if a.key in live and a.key in mine and a.key in WORKSPACES:
            return _url(WORKSPACES[a.key][0])
    return _url("dashboard")
