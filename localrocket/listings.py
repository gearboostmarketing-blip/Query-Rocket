"""Listings: is the business shown the same way everywhere (name, address, phone, website)?

One record of the truth (BusinessInfo). Each directory listing is checked against it: the Google profile through
Google's API, the client's own website and other listing pages by reading the page (schema.org data first, then the
text). Directories that block automated reading are marked "check by hand", with the link and the fix steps.
The Google profile and the website's schema can be updated from the truth with one press (never automatically)."""
import json
import re
from urllib.parse import urlparse

import httpx
from django.utils import timezone

from core.netguard import SafeTransport

from .models import BusinessInfo, Listing

TRANSPORT = None  # tests swap in httpx.MockTransport
UA = "Mozilla/5.0 (compatible; QueryRocketListingCheck/1.0; +https://gearboostmarketing.com)"

# key: (name, kind, where to claim or edit it, how to fix it)
DIRECTORIES = {
    "google": ("Google Business Profile", "core", "https://business.google.com/", "Edit the profile in Google, or press Send to Google here."),
    "website": ("The business's website", "core", "", "Update the footer and contact page; press Send to website for the hidden schema."),
    "bing": ("Bing Places", "core", "https://www.bingplaces.com/", "Sign in to Bing Places (it can import from Google) and edit the listing."),
    "apple": ("Apple Business Connect", "core", "https://businessconnect.apple.com/", "Sign in with an Apple ID, claim the place card, edit details."),
    "facebook": ("Facebook page", "core", "https://www.facebook.com/", "Page settings → Page info: name, address, phone, website, hours."),
    "yelp": ("Yelp", "core", "https://biz.yelp.com/", "Claim at biz.yelp.com, then Business information."),
    "bbb": ("Better Business Bureau", "core", "https://www.bbb.org/", "Sign in to the BBB business portal, or call the local BBB."),
    "nextdoor": ("Nextdoor", "core", "https://business.nextdoor.com/", "Claim the business page, then Edit page."),
    "foursquare": ("Foursquare (feeds many apps)", "aggregator", "https://foursquare.com/venue/claim", "Claim the venue; its data feeds Uber, Snapchat and more."),
    "dataaxle": ("Data Axle (feeds many directories)", "aggregator", "https://www.dataaxle.com/business-listings/", "Submit or correct the listing; it spreads to directories over weeks."),
    "localeze": ("Neustar Localeze (feeds many directories)", "aggregator", "https://www.neustarlocaleze.biz/", "Search the business, claim it, correct the details."),
    "yellowpages": ("Yellow Pages", "directory", "https://adsolutions.yp.com/listings/basic", "Claim the free listing and edit it."),
    "mapquest": ("MapQuest", "directory", "https://www.mapquest.com/", "MapQuest uses Yext and Foursquare data: fix those and it follows."),
    "manta": ("Manta", "directory", "https://www.manta.com/claim", "Claim the listing and edit company info."),
    "angi": ("Angi", "home", "https://office.angi.com/", "In Angi's pro dashboard: business profile."),
    "homeadvisor": ("HomeAdvisor", "home", "https://pro.homeadvisor.com/", "Pro dashboard → profile."),
    "houzz": ("Houzz", "home", "https://www.houzz.com/pro", "Houzz Pro → profile settings."),
    "thumbtack": ("Thumbtack", "home", "https://www.thumbtack.com/pro", "Pro app → profile."),
    "porch": ("Porch", "home", "https://pro.porch.com/", "Pro account → company profile."),
    "repairpal": ("RepairPal", "auto", "https://repairpal.com/shops", "Contact RepairPal shop support to update details."),
    "carfax": ("CARFAX for shops", "auto", "https://www.carfaxforlifecms.com/", "Shop account → business details."),
    "chamber": ("Local chamber of commerce", "directory", "", "Ask the chamber office to update the member listing."),
}
KINDS = {"core": "The ones that matter most", "aggregator": "Data suppliers (fix once, it spreads)", "directory": "Directories",
         "home": "Home services", "auto": "Auto repair"}
CORE = [k for k, v in DIRECTORIES.items() if v[1] == "core"]


# ------------------------------------------------------------------ comparing

SUFFIXES = re.compile(r"\b(llc|l\.l\.c|inc|incorporated|co|company|corp|corporation|ltd|the)\b\.?", re.I)
ABBR = {"street": "st", "road": "rd", "avenue": "ave", "drive": "dr", "lane": "ln", "boulevard": "blvd", "court": "ct",
        "highway": "hwy", "route": "rt", "suite": "ste", "north": "n", "south": "s", "east": "e", "west": "w", "place": "pl",
        "parkway": "pkwy", "circle": "cir", "pike": "pk", "terrace": "ter"}


def norm_name(v):
    v = SUFFIXES.sub(" ", (v or "").lower().replace("&", " and "))
    return re.sub(r"[^a-z0-9]+", "", v)


def norm_phone(v):
    d = re.sub(r"\D", "", v or "")
    return d[-10:] if len(d) >= 10 else d


def norm_street(v):
    words = re.sub(r"[^a-z0-9 ]+", " ", (v or "").lower()).split()
    words = [ABBR.get(w, w) for w in words]
    return " ".join(words)


def norm_site(v):
    h = (urlparse(v if "//" in (v or "") else f"https://{v}").hostname or "").lower()
    return h.removeprefix("www.")


def truth(info):
    return {"name": info.name, "street": " ".join(x for x in [info.street, info.street2] if x), "city": info.city,
            "postal": info.postal, "phone": info.phone, "website": info.website}


def compare(info, found):
    """Plain-English problems with what a listing shows, or [] when it matches."""
    issues = []
    if found.get("name") and norm_name(found["name"]) != norm_name(info.name):
        issues.append(f"Name shows “{found['name']}”, should be “{info.name}”.")
    if found.get("phone") and info.phone and norm_phone(found["phone"]) != norm_phone(info.phone):
        issues.append(f"Phone shows {found['phone']}, should be {info.phone}.")
    if not info.service_area and found.get("street") and info.street:
        a, b = norm_street(found["street"]), norm_street(info.street)
        num_a, num_b = re.match(r"\d+", a), re.match(r"\d+", b)
        if (num_a and num_b and num_a.group() != num_b.group()) or (b not in a and a not in b):
            issues.append(f"Street shows “{found['street']}”, should be “{info.street}”.")
    if found.get("postal") and info.postal and found["postal"][:5] != info.postal[:5]:
        issues.append(f"ZIP shows {found['postal']}, should be {info.postal}.")
    if found.get("website") and info.website and norm_site(found["website"]) != norm_site(info.website):
        issues.append(f"Website shows {found['website']}, should be {info.website}.")
    return issues


# ------------------------------------------------------------------ reading a page

def _ld_items(html):
    for m in re.finditer(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            data = json.loads(m.group(1).strip())
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            d = stack.pop()
            if isinstance(d, dict):
                if "@graph" in d:
                    stack += d["@graph"] if isinstance(d["@graph"], list) else [d["@graph"]]
                yield d
            elif isinstance(d, list):
                stack += d


BUSINESS_TYPES = re.compile(r"LocalBusiness|Organization|Store|Service|Contractor|AutoRepair|Plumber|Electrician|Restaurant|"
                            r"HomeAndConstructionBusiness|ProfessionalService|Dentist|Attorney|RoofingContractor|HVACBusiness", re.I)


def read_page(html, info):
    """What a page says about the business: schema.org data when it has it, else what the visible text contains."""
    found = {}
    for d in _ld_items(html):
        t = d.get("@type")
        t = " ".join(t) if isinstance(t, list) else str(t or "")
        if not BUSINESS_TYPES.search(t):
            continue
        addr = d.get("address") or {}
        if isinstance(addr, list):
            addr = addr[0] if addr else {}
        found = {"name": str(d.get("name") or "")[:200], "phone": str(d.get("telephone") or "")[:40],
                 "website": str(d.get("url") or "")[:300]}
        if isinstance(addr, dict):
            found.update({"street": str(addr.get("streetAddress") or "")[:200], "city": str(addr.get("addressLocality") or "")[:100],
                          "postal": str(addr.get("postalCode") or "")[:20]})
        found = {k: v for k, v in found.items() if v}
        if found:
            found["from"] = "schema"
            return found
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    digits = re.sub(r"\D", "", text)
    out = {"from": "text"}
    if info.phone:
        p = norm_phone(info.phone)
        out["phone_on_page"] = bool(p and p in digits)
    if info.street:
        num = re.match(r"\d+", info.street.strip())
        out["street_on_page"] = bool(num and re.search(rf"\b{num.group()}\b", text))
    out["name_on_page"] = norm_name(info.name)[:12] in norm_name(text)
    return out


def check_text(found, info):
    issues = []
    if found.get("phone_on_page") is False and info.phone:
        issues.append(f"The phone number {info.phone} isn't on the page.")
    if found.get("street_on_page") is False and info.street and not info.service_area:
        issues.append(f"The address {info.street} isn't on the page.")
    if found.get("name_on_page") is False:
        issues.append(f"“{info.name}” isn't on the page.")
    return issues


def fetch(url):
    with httpx.Client(transport=TRANSPORT or SafeTransport(), timeout=20, follow_redirects=True, max_redirects=5,
                      headers={"User-Agent": UA, "Accept": "text/html"}) as h:
        r = h.get(url)
    return r.status_code, r.text[:800_000]


# ------------------------------------------------------------------ checking

def info_for(client):
    info = BusinessInfo.objects.filter(client=client).first()
    if info:
        return info
    from crm.models import PhoneSettings
    from crm.hours import WEEKDAYS_8_5
    ps = PhoneSettings.objects.filter(client=client).first()
    site = client.main
    return BusinessInfo.objects.create(client=client, name=client.name, website=site.url if site else "",
                                       phone=ps.business_number if ps else "", hours=WEEKDAYS_8_5)


def ensure_listings(client):
    """The core directories are always on the list."""
    have = set(Listing.objects.filter(client=client).values_list("directory", flat=True))
    for key in CORE:
        if key not in have:
            Listing.objects.create(client=client, directory=key, url=client.main.url if key == "website" and client.main else "")
    return Listing.objects.filter(client=client)


def _google_found(client):
    from .models import GbpLink
    from . import gbp
    link = GbpLink.objects.filter(client=client).select_related("account").first()
    if not link or not link.account or not link.location_name:
        return None, "Link the Google profile first (Local Rocket → Google profile)."
    try:
        d = gbp.location_details(link.account, link.location_name)
    except Exception as exc:  # noqa: BLE001 - shown on the page
        return None, str(exc)[:200]
    addr = d.get("storefrontAddress") or {}
    return {"name": d.get("title", ""), "phone": (d.get("phoneNumbers") or {}).get("primaryPhone", ""),
            "website": d.get("websiteUri", ""), "street": " ".join(addr.get("addressLines", [])),
            "city": addr.get("locality", ""), "postal": addr.get("postalCode", ""), "from": "google"}, ""


def check(listing, user=None):
    info = info_for(listing.client)
    listing.checked_at, listing.checked_by = timezone.now(), ""
    if listing.directory == "google":
        found, err = _google_found(listing.client)
        if err:
            listing.status, listing.issues, listing.found = Listing.ERROR, [err], {}
        else:
            listing.found, listing.issues = found, compare(info, found)
            listing.status = Listing.MISMATCH if listing.issues else Listing.MATCH
        listing.save()
        return listing
    if not listing.url:
        listing.status, listing.issues = Listing.MISSING, ["Add the listing's link, or create the listing."]
        listing.save()
        return listing
    try:
        status, html = fetch(listing.url)
    except Exception as exc:  # noqa: BLE001
        listing.status, listing.issues = Listing.ERROR, [f"Couldn't open the page ({exc.__class__.__name__})."]
        listing.save()
        return listing
    if status == 404 or status == 410:
        listing.status, listing.issues = Listing.MISSING, ["The page is gone. The listing may have been removed."]
    elif status in (401, 403, 429, 503) or re.search(r"captcha|are you a robot|access denied", html[:5000], re.I):
        listing.status, listing.issues = Listing.MANUAL, ["This site blocks automatic checks. Open it and compare by hand."]
    elif status >= 400:
        listing.status, listing.issues = Listing.ERROR, [f"The page answered with an error ({status})."]
    else:
        found = read_page(html, info)
        listing.found = found
        listing.issues = compare(info, found) if found.get("from") == "schema" else check_text(found, info)
        listing.status = Listing.MISMATCH if listing.issues else Listing.MATCH
    listing.save()
    return listing


def check_all(client):
    for listing in ensure_listings(client):
        if listing.status == Listing.MANUAL and listing.checked_by:
            continue  # a person checked it; don't overwrite their answer with "check by hand"
        check(listing)


def score(client):
    rows = list(Listing.objects.filter(client=client).exclude(status=Listing.UNCHECKED))
    if not rows:
        return None
    good = sum(1 for r in rows if r.status == Listing.MATCH)
    return round(100 * good / len(rows))


# ------------------------------------------------------------------ sending the truth out

def google_fields(info):
    fields = {"title": info.name}
    if info.phone:
        fields["phoneNumbers"] = {"primaryPhone": info.phone}
    if info.website:
        fields["websiteUri"] = info.website
    if info.hours:
        from crm.hours import DAYS
        days = dict(zip(DAYS, ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]))
        periods = []
        for d, ranges in info.hours.items():
            for a, b in ranges:
                ah, am = map(int, a.split(":"))
                bh, bm = map(int, b.split(":"))
                periods.append({"openDay": days[d], "openTime": {"hours": ah, "minutes": am}, "closeDay": days[d],
                                "closeTime": {"hours": bh, "minutes": bm}})
        fields["regularHours"] = {"periods": periods}
    if info.description:
        fields["profile"] = {"description": info.description[:750]}
    return fields


def send_to_google(client):
    """Push name, phone, website, hours and description to the Google profile. Address changes are left to Google's
    own screens: they can trigger re-verification of the business."""
    from .models import GbpLink
    from . import gbp
    link = GbpLink.objects.filter(client=client).select_related("account").first()
    if not link or not link.account or not link.location_name:
        return "Link the Google profile first (Local Rocket → Google profile)."
    try:
        gbp.update_location(link.account, link.location_name, google_fields(info_for(client)))
    except Exception as exc:  # noqa: BLE001
        return str(exc)[:300]
    return ""


SCHEMA_DAYS = {"mon": "Monday", "tue": "Tuesday", "wed": "Wednesday", "thu": "Thursday", "fri": "Friday", "sat": "Saturday", "sun": "Sunday"}


def schema(info):
    """schema.org LocalBusiness for the website's <head>."""
    d = {"@context": "https://schema.org", "@type": "LocalBusiness", "name": info.name}
    if info.website:
        d["url"] = info.website
    if info.phone:
        d["telephone"] = info.phone
    if info.email:
        d["email"] = info.email
    if info.description:
        d["description"] = info.description[:500]
    if info.street and not info.service_area:
        d["address"] = {"@type": "PostalAddress", "streetAddress": " ".join(x for x in [info.street, info.street2] if x),
                        "addressLocality": info.city, "addressRegion": info.region, "postalCode": info.postal, "addressCountry": info.country}
    elif info.city:
        d["areaServed"] = {"@type": "City", "name": f"{info.city}, {info.region}".strip(", ")}
    if info.hours:
        d["openingHoursSpecification"] = [{"@type": "OpeningHoursSpecification", "dayOfWeek": SCHEMA_DAYS[k], "opens": a, "closes": b}
                                          for k, ranges in info.hours.items() for a, b in ranges]
    return d


def send_to_website(client):
    from core import connector
    site = client.main
    if not site or not connector._plugin_at_least(site, "1.7.0"):
        return "Needs the Query Rocket Connector plugin 1.7.0+ on the website."
    try:
        connector.call(site, "POST", "/schema", {"schema": schema(info_for(client))}, timeout=20)
    except connector.ConnectorError as exc:
        return str(exc)[:300]
    return ""
