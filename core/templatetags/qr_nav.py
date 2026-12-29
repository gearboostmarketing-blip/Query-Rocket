"""The bar at the top of every client page: client name, site picker, area tabs and the area's own tabs."""
from django import template
from django.urls import NoReverseMatch, reverse

from .. import areas

register = template.Library()
# Opened now and then, so they sit behind "More" at the end of the tabs.
SETUP_TABS = {"site_google", "site_autopilot", "site_connect", "aieo:page", "crm:setup", "crm:website", "crm:automations", "crm:forms", "data:setup"}


def _url(name, site_id):
    try:
        return reverse(name, args=[site_id])
    except NoReverseMatch:
        return ""


@register.inclusion_tag("core/_sitebar.html", takes_context=True)
def sitebar(context, site):
    request = context["request"]
    match = getattr(request, "resolver_match", None)
    n = getattr(match, "url_name", "") or ""
    if getattr(match, "namespace", ""):
        n = f"{match.namespace}:{n}"
    user = request.user
    client = site.client if site.client_id else None
    mine = context.get("user_areas") or areas.user_keys(user)
    shown = [k for k in areas.client_keys(client) if k in mine]
    current = areas.page_area(match) or "seo"
    if n == areas.CHECKLIST_PAGE:
        current = areas.checklist_area(request)
    main = site.client_main

    from .. import workspaces
    other_apps = []   # the same client in the person's other apps (never shown to people with one app)
    for key in shown:
        if key == current:
            continue
        home = areas.AREA_HOME.get(key)
        target = site.id if key == "seo" else main.id
        href = _url(home, target) if home else ""
        if href:
            other_apps.append({"name": workspaces.MENU_LABELS.get(key, areas.BY_KEY[key].label), "href": href})

    subtabs = []
    for name, label, staff_only, also in areas.SUBTABS.get(current, []):
        if staff_only and not user.is_staff:
            continue
        href = _url(name, site.id if current == "seo" else main.id)
        if name == areas.CHECKLIST_PAGE:
            href = _url(name, main.id) + (f"?area={current}" if current != "seo" else "")
        if href:
            subtabs.append({"label": label, "href": href, "on": n == name or n in also, "name": name, "setup": name in SETUP_TABS})
    if current == "seo" and "seo" in shown:
        subtabs.append({"label": "Results", "href": reverse("results") + f"?site={site.id}", "on": False, "name": "results", "setup": True})
    more = [t for t in subtabs if t["setup"]]
    subtabs = [t for t in subtabs if not t["setup"]]

    sites = site.client_sites if client else [site]
    return {
        "site": site, "client": client, "sites": sites if len(sites) > 1 else [],
        "other_apps": other_apps, "show_sites": current == "seo",
        "subtabs": subtabs, "more": more, "more_on": any(t["on"] for t in more), "area": workspaces.MENU_LABELS.get(current, areas.BY_KEY[current].label), "waiting": context.get("nav_waiting_by_site", {}).get(site.id, 0),
        "here": n, "request": request,
    }


@register.filter
def get_item(d, key):
    """{{ mydict|get_item:key }} for dicts keyed by ids."""
    try:
        return d.get(key) if d else None
    except AttributeError:
        return None
