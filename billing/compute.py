"""Works out who owes what for a month. Pure reading: nothing here talks to Stripe or saves anything.

    for p in compute.payers(month):
        p.key, p.name, p.lines, p.total_cents, p.skip  # skip is why they aren't billed ("" when they are)
"""
from dataclasses import dataclass, field

from core.models import TIERS, Agency, Client

from .models import AgencyBilling, ClientBilling, month_start

TIER_LABEL = dict(TIERS)


@dataclass
class Payer:
    key: str                     # "c12" (client) or "a3" (agency)
    kind: str                    # "client" or "agency"
    name: str
    email: str = ""
    client: Client = None
    agency: Agency = None
    lines: list = field(default_factory=list)
    skip: str = ""               # why not billed this month
    clients: list = field(default_factory=list)  # partner payers: the client names covered

    @property
    def total_cents(self):
        return sum(line["cents"] for line in self.lines)

    @property
    def billable(self):
        return not self.skip and self.total_cents > 0


def agency_billing(agency):
    if agency is None:
        return None
    ab = getattr(agency, "_billing_cache", None)
    if ab is None:
        ab, _ = AgencyBilling.objects.get_or_create(agency=agency)
        agency._billing_cache = ab
    return ab


def _ordered_sites(client):
    """Main site first, then the rest in the order they were added."""
    sites = sorted(client.sites.all(), key=lambda s: s.id)
    main = client.main
    return [main] + [s for s in sites if s.id != main.id] if main else sites


def payers(month=None):
    month = month_start(month)
    out, partner = [], {}
    clients = Client.objects.select_related("agency").prefetch_related("sites").order_by("name")
    billing = {b.client_id: b for b in ClientBilling.objects.all()}
    for client in clients:
        sites = _ordered_sites(client)
        if not sites:
            continue
        ab = agency_billing(client.agency)
        if ab and ab.mode == AgencyBilling.PARTNER:
            p = partner.get(ab.agency_id)
            if p is None:
                p = partner[ab.agency_id] = Payer(key=f"a{ab.agency_id}", kind="agency", name=ab.payer_name,
                                                   email=ab.bill_email, agency=ab.agency)
            tier = sites[0].seo_tier
            p.clients.append(client.name)
            p.lines.append({"description": f"{client.name}: {TIER_LABEL.get(tier, tier)} plan", "cents": ab.rate_for(tier)})
            for s in sites[1:]:
                p.lines.append({"description": f"{client.name}: extra site {s.domain}", "cents": ab.extra_site_cents})
            continue

        cb = billing.get(client.id)
        p = Payer(key=f"c{client.id}", kind="client", name=cb.payer_name if cb else client.name,
                  email=cb.bill_email if cb else "", client=client)
        if not cb or not cb.price_cents:
            p.skip = "No price set"
        elif cb.paused:
            p.skip = "Paused"
        elif cb.starts_on and month_start(cb.starts_on) > month:
            p.skip = f"Starts {cb.starts_on:%B %Y}"
        else:
            p.lines.append({"description": f"{client.name}: monthly plan, {month:%B %Y}", "cents": cb.price_cents})
            for s in sites[cb.included_sites:]:
                p.lines.append({"description": f"Extra site: {s.domain}", "cents": cb.extra_site_cents})
        out.append(p)

    for p in partner.values():
        if not p.email:
            p.skip = "Add a billing email for the agency"
        out.append(p)
    for p in out:
        if p.kind == "client" and not p.skip and not p.email:
            p.skip = "Add a billing email"
    out.sort(key=lambda p: (p.kind != "agency", p.name.lower()))
    return out


def money(cents):
    cents = int(cents or 0)
    return f"${cents // 100:,}.{cents % 100:02d}"
