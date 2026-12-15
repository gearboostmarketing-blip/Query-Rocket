"""Turns a scan's gaps into actions a person can put on the checklist."""
from django.db.models import F

from core import checklists

from . import score
from .models import Action

STANDING = [
    ("bing-places", "Claim and complete the Bing Places listing",
     "ChatGPT's web answers lean on Bing. Make sure the business has a verified Bing Places listing with the same name, "
     "address, phone, hours and categories as Google."),
    ("apple-business", "Claim Apple Business Connect",
     "Apple Maps and Siri answers come from Apple Business Connect. Claim the place card and match the Google details."),
]


def _upsert(client, kind, key, title, detail, weight):
    obj, made = Action.objects.get_or_create(client=client, kind=kind, key=key[:300],
                                             defaults={"title": title[:300], "detail": detail, "weight": weight})
    if not made:
        Action.objects.filter(id=obj.id).update(weight=F("weight") + weight, detail=detail or obj.detail)
    return made


def from_scan(site, scan):
    """Create or strengthen actions from a finished scan. Returns how many are new."""
    client = site.client
    if client is None or scan is None:
        return 0
    own = [s.domain for s in client.sites.all()]
    g = score.gaps(scan, own)
    new = 0
    for domain, n in g["sources"]:
        if n < 2:
            continue
        new += _upsert(client, Action.CITATION, domain, f"Get {client.name} onto {domain}",
                       f"AI answers cited {domain} {n} times when they didn't name {client.name}. Find the page they cite "
                       "and get listed, reviewed or mentioned there (honestly: a real listing, profile or customer story).", n)
    for fact, n in g["facts"]:
        new += _upsert(client, Action.FACT, fact, f"Fix a wrong fact AI repeats: {fact}",
                       "Correct it on the website, Google Business Profile, Bing Places and any listing that says it, "
                       "so engines stop repeating it.", n)
    for q in g["missing"]:
        cited_never = q in g["never_cited"]
        new += _upsert(client, Action.PAGE, q, f"Answer on the site: “{q}”",
                       "None of the engines named the business for this question"
                       + (" or cited its site" if cited_never else "")
                       + ". Give it a clear, answer-first page or section: a direct one- or two-sentence answer at the top, "
                         "then specifics (prices, areas served, proof).", 1)
    tech = site.tech or {}
    if tech.get("ai_bots_blocked"):
        new += _upsert(client, Action.ACCESS, "robots", "Let AI search engines read the site",
                       "robots.txt blocks " + ", ".join(tech["ai_bots_blocked"][:5]) + ". Unless that's on purpose, allow the "
                       "search and user agents (OAI-SearchBot, ChatGPT-User, Claude-SearchBot, PerplexityBot).", 1)
    for key, title, detail in STANDING:
        new += _upsert(client, Action.LISTING, key, title, detail, 0)
    return new


def to_checklist(action, user=None):
    """Put an action on this month's SEO checklist for the client's main site."""
    from core.models import ChecklistEntry
    site = action.client.main
    cl = checklists.for_month(site)
    e = ChecklistEntry.objects.create(checklist=cl, title=action.title[:200], help=action.detail[:400], area="seo",
                                      category="agentic", order=5, assignee=user)
    action.checklist_entry, action.status = e, Action.PLANNED
    action.save(update_fields=["checklist_entry", "status"])
    return e
