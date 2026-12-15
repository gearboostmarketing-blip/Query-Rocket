"""Marketing plans: what a client gets, how often. Plan commitments become monthly checklist tasks.

A commitment is a small dict:
    {"id": "k3f9a2", "area": "social", "what": "Social posts", "count": 3, "per": "week", "who": 4}
`id` stays the same when the commitment is edited, so this month's task follows the edit instead of duplicating.
"""
import calendar
import secrets
from datetime import date

from . import areas
from .models import PERIODS, TIERS, ClientPlan, PlanTemplate

PER = dict(PERIODS)
MAX_COMMITMENTS = 40

# Suggestions shown while typing a commitment. Anything else can be typed too.
SUGGESTIONS = {
    "seo": ["Blog posts", "Service pages", "Location pages", "Citations built", "Backlinks earned", "Technical review"],
    "local": ["Google Business Profile posts", "Review requests sent", "Review replies", "Photos added to GBP", "Q&A answered"],
    "content": ["Blog posts", "Lead magnets", "Content planning meeting", "Case studies", "Videos"],
    "social": ["Facebook posts", "Instagram posts", "LinkedIn posts", "Social posts", "Reels or short videos"],
    "email": ["Newsletters", "Promotional emails", "Automation review"],
    "crm": ["Lead follow-up review", "Pipeline review with the client"],
    "data": ["Monthly report", "Strategy call", "Attribution review"],
    "success": ["Client check-in call", "Monthly planning meeting", "Quarterly review"],
}


def new_id():
    return "k" + secrets.token_hex(3)


def clean_commitments(rows, allowed_people=None):
    """Validate commitments from a form or template. Drops blank rows, clamps numbers, keeps known areas only."""
    out, seen = [], set()
    for r in rows or []:
        what = " ".join(str(r.get("what") or "").split())[:120]
        if not what:
            continue
        area = r.get("area") if r.get("area") in areas.BY_KEY else "seo"
        per = r.get("per") if r.get("per") in PER else "month"
        try:
            count = max(1, min(500, int(r.get("count") or 1)))
        except (TypeError, ValueError):
            count = 1
        who = r.get("who")
        try:
            who = int(who) if who not in (None, "") else None
        except (TypeError, ValueError):
            who = None
        if who is not None and allowed_people is not None and who not in allowed_people:
            who = None
        cid = str(r.get("id") or "")
        if not cid.startswith("k") or len(cid) > 20 or cid in seen:
            cid = new_id()
        seen.add(cid)
        out.append({"id": cid, "area": area, "what": what, "count": count, "per": per, "who": who})
        if len(out) >= MAX_COMMITMENTS:
            break
    return out


def rows_from_post(post):
    """Commitment rows from a form: parallel lists c_id, c_area, c_what, c_count, c_per, c_who."""
    keys = ("id", "area", "what", "count", "per", "who")
    cols = {k: post.getlist(f"c_{k}") for k in keys}
    n = max((len(v) for v in cols.values()), default=0)
    return [{k: (cols[k][i] if i < len(cols[k]) else "") for k in keys} for i in range(n)]


def weeks_in(month):
    """Mondays in the month: how many 'a week' tasks it gets."""
    days = calendar.monthrange(month.year, month.month)[1]
    return sum(1 for d in range(1, days + 1) if date(month.year, month.month, d).weekday() == 0)


def task_for(c, month):
    """(title, help) for a commitment in a month, or None when it isn't due that month (quarterly ones)."""
    if c["per"] == "quarter":
        if month.month not in (1, 4, 7, 10):
            return None
        return f"{c['what']}: {c['count']} this quarter", "From the client's plan, due by the end of the quarter."
    if c["per"] == "week":
        n = c["count"] * weeks_in(month)
        return f"{c['what']}: {n} this month", f"From the client's plan: {c['count']} a week."
    return f"{c['what']}: {c['count']} this month", "From the client's plan."


def describe(c):
    return f"{c['what']}: {c['count']} {PER.get(c['per'], c['per'])}"


def plan_for(client, create=True):
    if client is None:
        return None
    plan = ClientPlan.objects.filter(client=client).first()
    if plan is None and create:
        plan = ClientPlan.objects.create(client=client)
    return plan


def apply_template(client, template, who=""):
    """Copy a template onto a client: areas, SEO tier, commitments (fresh ids), and the price when none is set.
    Returns a short note about the price for the message."""
    from .views_clients import set_client_tier
    plan = plan_for(client)
    plan.template, plan.name = template, template.name
    plan.commitments = clean_commitments([{**c, "id": ""} for c in template.commitments])
    plan.updated_by = who
    plan.save()
    client.areas = areas.clean_selection(template.areas)
    client.save(update_fields=["areas"])
    if template.seo_tier in dict(TIERS):
        set_client_tier(client, template.seo_tier)
    note = ""
    if template.price_cents:
        from billing.compute import agency_billing, money
        from billing.models import AgencyBilling, ClientBilling
        ab = agency_billing(client.agency)
        if not (ab and ab.mode == AgencyBilling.PARTNER):
            cb, _ = ClientBilling.objects.get_or_create(client=client)
            if not cb.price_cents:
                cb.price_cents = template.price_cents
                cb.save(update_fields=["price_cents"])
                note = f" Price set to {money(cb.price_cents)} a month."
            elif cb.price_cents != template.price_cents:
                note = f" Kept their price of {money(cb.price_cents)} (the plan suggests {money(template.price_cents)})."
    sync_client(client)
    return note


def sync_client(client):
    """Bring this month's checklists in line with the client's areas and plan."""
    from . import checklists
    for site in client.sites.all():
        checklists.sync_tier(site)
