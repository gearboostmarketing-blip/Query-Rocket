"""Each area of the platform is its own workspace: its own place in the menu, its own client list, its own pages.
A marketer only sees the workspaces they were given, so an SEO specialist never wanders into Email.

The menu shows a workspace's own pages underneath it while you're in it."""
from django.urls import NoReverseMatch, reverse

from . import areas

# key -> (home url name, [(label, url name, query string)])
WORKSPACES = {
    "seo": ("dashboard", [("All clients", "dashboard", ""), ("Fix queue", "all_fixes", ""), ("Results", "results", ""),
                          ("Google data", "google_home", ""), ("Ubersuggest", "ubersuggest_home", ""), ("Reports", "reports_home", ""), ("Checklists", "checklists_home", "?area=seo")]),
    "local": ("local:home", [("All clients", "local:home", ""), ("Checklists", "checklists_home", "?area=local")]),
    "content": ("content:home", [("All clients", "content:home", ""), ("Calendar", "content:calendar_all", ""), ("Checklists", "checklists_home", "?area=content")]),
    "social": ("social:home", [("All clients", "social:home", ""), ("Calendar", "social:calendar_all", ""), ("Post queue", "social:queue_all", ""), ("Checklists", "checklists_home", "?area=social")]),
    "email": ("email:all", [("All clients", "email:all", ""), ("Checklists", "checklists_home", "?area=email")]),
    "crm": ("crm:home", [("All clients", "crm:home", ""), ("Today", "crm:today_all", ""), ("Inbox", "crm:inbox_all", ""),
                         ("Bookings", "crm:bookings_all", ""), ("Checklists", "checklists_home", "?area=crm")]),
    "data": ("data:home", [("All clients", "data:home", ""), ("Checklists", "checklists_home", "?area=data")]),
    "success": ("success:home", [("All clients", "success:home", ""), ("Calendar", "success:calendar", ""), ("Checklists", "checklists_home", "?area=success")]),
}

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


# Each workspace is presented as its own app. (key, name, what it's for, light colour, dark colour)
APPS = {
    "hq": ("Rocket HQ", "Scorecard, clients, billing", "#3f4a5a", "#a9b6c8"),
    "seo": ("Query Rocket", "SEO", "#6d3bd7", "#a07cf0"),
    "local": ("Local Rocket", "Google profile and reviews", "#1f8a5b", "#4cc38a"),
    "content": ("Copy Rocket", "Content", "#c2571b", "#f08a4b"),
    "social": ("Post Rocket", "Social", "#c2387a", "#ef6fa9"),
    "email": ("Mail Rocket", "Email", "#1f6fd1", "#6aa6ff"),
    "crm": ("Lead Rocket", "Leads and calls", "#0f8a8a", "#3cc4c4"),
    "data": ("Data Rocket", "Data and reports", "#3b4fd6", "#8191ff"),
    "success": ("Success Rocket", "Client success", "#b83a3a", "#ef7a7a"),
}


def app(key):
    name, about, light, dark = APPS.get(key or "hq", APPS["hq"])
    return {"key": key or "hq", "name": name, "about": about, "light": light, "dark": dark}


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
        out.append({"key": a.key, "label": a.label, "href": _url(home) + "", "on": here == a.key, "items": items, "icon": ICONS[a.key]})
    return out, here


def apps_for(user, live, spaces):
    out = [dict(app(w["key"]), href=w["href"]) for w in spaces]
    if user.is_superuser:
        out.insert(0, dict(app("hq"), href=_url("home")))
    elif user.is_staff:  # teammates who manage clients and the team, without the owner's scorecard
        out.insert(0, dict(app("hq"), name="Rocket HQ", about="Clients and team", href=_url("clients")))
    return out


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
