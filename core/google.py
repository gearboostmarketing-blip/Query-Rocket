"""Google sign-in plus the three APIs Query Rocket reads: Search Console, GA4 Admin, GA4 Data.

Plain HTTP with httpx, no Google SDK. Read-only scopes, plus one optional extra: permission to send
email as the account (gmail.send), asked for only when you turn on "Send with your Google account".
"""
from datetime import timedelta
from urllib.parse import quote, urlencode

import httpx
from django.conf import settings
from django.utils import timezone

from . import conf
from .crypto import decrypt, encrypt

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
GSC = "https://www.googleapis.com/webmasters/v3"
GA_ADMIN = "https://analyticsadmin.googleapis.com/v1beta"
GA_DATA = "https://analyticsdata.googleapis.com/v1beta"
SCOPES = [
    "openid", "email",
    "https://www.googleapis.com/auth/webmasters.readonly",
    "https://www.googleapis.com/auth/analytics.readonly",
]

GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"

# Tests swap this for httpx.MockTransport.
TRANSPORT = None


class GoogleError(Exception):
    pass


def configured():
    return bool(conf.get("GOOGLE_CLIENT_ID") and conf.get("GOOGLE_CLIENT_SECRET"))


def _http():
    return httpx.Client(timeout=60, transport=TRANSPORT)


GBP_SCOPE = "https://www.googleapis.com/auth/business.manage"


def auth_url(state, send_mail=False, gbp=False):
    scopes = SCOPES + ([GMAIL_SEND_SCOPE] if send_mail else []) + ([GBP_SCOPE] if gbp else [])
    return AUTH_URL + "?" + urlencode({
        "client_id": conf.get("GOOGLE_CLIENT_ID"),
        "redirect_uri": settings.GOOGLE_REDIRECT_URI,
        "response_type": "code",
        "scope": " ".join(scopes),
        "access_type": "offline",
        "prompt": "consent",          # always returns a refresh token
        "include_granted_scopes": "true",
        "state": state,
    })


def exchange_code(code):
    """Returns (email, refresh_token, access_token, expires_in, granted_scopes)."""
    with _http() as h:
        r = h.post(TOKEN_URL, data={
            "code": code, "client_id": conf.get("GOOGLE_CLIENT_ID"), "client_secret": conf.get("GOOGLE_CLIENT_SECRET"),
            "redirect_uri": settings.GOOGLE_REDIRECT_URI, "grant_type": "authorization_code",
        })
        if r.status_code != 200:
            raise GoogleError(f"Google refused the sign-in: {r.text[:300]}")
        tok = r.json()
        info = h.get(USERINFO_URL, headers={"Authorization": f"Bearer {tok['access_token']}"}).json()
    if not tok.get("refresh_token"):
        raise GoogleError("Google didn't return a refresh token. Remove Query Rocket at myaccount.google.com/permissions and connect again.")
    return (info.get("email", ""), tok["refresh_token"], tok["access_token"], tok.get("expires_in", 3600),
            tok.get("scope", ""))


def save_account(email, refresh_token, access_token, expires_in, scopes=None):
    from .models import GoogleAccount
    defaults = {
        "refresh_token_enc": encrypt(refresh_token),
        "access_token_enc": encrypt(access_token),
        "access_expires_at": timezone.now() + timedelta(seconds=expires_in - 120),
        "last_error": "",
    }
    if scopes is not None:  # Google lists every scope this sign-in holds (include_granted_scopes)
        defaults["can_send_mail"] = GMAIL_SEND_SCOPE in scopes.split()
        defaults["can_manage_gbp"] = GBP_SCOPE in scopes.split()
    acct, _ = GoogleAccount.objects.update_or_create(email=email, defaults=defaults)
    return acct


def send_raw_email(account, raw_bytes):
    """Send one RFC 822 message through Gmail's API (HTTPS, so DigitalOcean's SMTP block doesn't apply)."""
    import base64
    with _http() as h:
        r = h.post(GMAIL_SEND_URL, headers={"Authorization": f"Bearer {access_token(account)}"},
                   json={"raw": base64.urlsafe_b64encode(raw_bytes).decode()})
    if r.status_code == 403 and "insufficient" in r.text.lower():
        raise GoogleError(f"{account.email} hasn't allowed Query Rocket to send email. Click 'Allow sending' in Master setup, Email.")
    if r.status_code == 403 and "gmail.googleapis.com" in r.text and "disabled" in r.text.lower():
        raise GoogleError("The Gmail API is turned off in your Google Cloud project. Enable it (APIs & Services, Library, Gmail API).")
    if r.status_code >= 400:
        raise GoogleError(f"Gmail refused the email ({r.status_code}): {r.text[:300]}")
    return r.json()


def access_token(account):
    if account.access_expires_at and account.access_expires_at > timezone.now():
        tok = decrypt(account.access_token_enc)
        if tok:
            return tok
    with _http() as h:
        r = h.post(TOKEN_URL, data={
            "client_id": conf.get("GOOGLE_CLIENT_ID"), "client_secret": conf.get("GOOGLE_CLIENT_SECRET"),
            "refresh_token": decrypt(account.refresh_token_enc), "grant_type": "refresh_token",
        })
    if r.status_code != 200:
        account.last_error = "Google sign-in expired or was revoked. Reconnect this account."
        account.save(update_fields=["last_error"])
        raise GoogleError(account.last_error)
    tok = r.json()
    account.access_token_enc = encrypt(tok["access_token"])
    account.access_expires_at = timezone.now() + timedelta(seconds=tok.get("expires_in", 3600) - 120)
    account.last_error = ""
    account.save(update_fields=["access_token_enc", "access_expires_at", "last_error"])
    return tok["access_token"]


def _call(account, method, url, **kw):
    with _http() as h:
        r = h.request(method, url, headers={"Authorization": f"Bearer {access_token(account)}"}, **kw)
    if r.status_code == 403:
        raise GoogleError(f"This Google account doesn't have access ({url.split('/v')[0]}). {r.text[:200]}")
    if r.status_code >= 400:
        raise GoogleError(f"Google API error {r.status_code}: {r.text[:300]}")
    return r.json()


# ---------------------------------------------------------------- listing properties

def list_gsc_properties(account):
    data = _call(account, "GET", f"{GSC}/sites")
    return sorted(
        (s["siteUrl"] for s in data.get("siteEntry", []) if s.get("permissionLevel") != "siteUnverifiedUser"),
    )


def list_ga4_properties(account):
    out, token = [], None
    while True:
        params = {"pageSize": 200, **({"pageToken": token} if token else {})}
        data = _call(account, "GET", f"{GA_ADMIN}/accountSummaries", params=params)
        for acct in data.get("accountSummaries", []):
            for p in acct.get("propertySummaries", []):
                out.append({"id": p["property"], "name": f"{p.get('displayName', '')} ({acct.get('displayName', '')})"})
        token = data.get("nextPageToken")
        if not token:
            return sorted(out, key=lambda x: x["name"].lower())


def guess_gsc_property(properties, domain):
    """The best Search Console property for a site: its own domain property, then a URL-prefix property for exactly
    this host, then the parent domain's property (sc-domain:example.com also covers shop.example.com)."""
    domain = domain.lower().removeprefix("www.")
    for p in properties:
        if p == f"sc-domain:{domain}":
            return p
    for p in properties:
        if not p.startswith("sc-domain:") and _host(p) == domain:
            return p
    parents = [p for p in properties if p.startswith("sc-domain:") and domain.endswith("." + p.removeprefix("sc-domain:"))]
    return max(parents, key=len) if parents else ""


def _host(uri):
    from urllib.parse import urlparse
    return urlparse(uri if "://" in uri else f"https://{uri}").netloc.lower().removeprefix("www.")


def ga4_stream_hosts(account, properties, limit=150):
    """{property id: {website hosts}} from each GA4 property's web data streams. One call per property,
    done once per account so matching many sites doesn't repeat them."""
    out = {}
    for p in properties[:limit]:
        try:
            data = _call(account, "GET", f"{GA_ADMIN}/{p['id']}/dataStreams")
        except GoogleError:
            continue
        out[p["id"]] = {_host(s.get("webStreamData", {}).get("defaultUri", "")) for s in data.get("dataStreams", [])
                        if (s.get("webStreamData") or {}).get("defaultUri")}
    return out


def guess_ga4_property(properties, stream_hosts, domain):
    """The GA4 property with a website stream for this domain, or else one for its parent domain (a shop on a
    subdomain is often tracked by the main site's property), or None."""
    domain = domain.lower().removeprefix("www.")
    for p in properties:
        if domain in stream_hosts.get(p["id"], set()):
            return p
    for p in properties:
        if any(h and domain.endswith("." + h) for h in stream_hosts.get(p["id"], set())):
            return p
    return None


# ---------------------------------------------------------------- pulling data

def search_analytics(account, prop, start, end, dimensions, row_limit=25000, max_rows=500000):
    url = f"{GSC}/sites/{quote(prop, safe='')}/searchAnalytics/query"
    rows, start_row = [], 0
    while start_row < max_rows:
        data = _call(account, "POST", url, json={
            "startDate": start.isoformat(), "endDate": end.isoformat(), "dimensions": dimensions,
            "rowLimit": row_limit, "startRow": start_row, "dataState": "final",
        })
        batch = data.get("rows", [])
        rows.extend(batch)
        if len(batch) < row_limit:
            break
        start_row += row_limit
    return rows


def ga4_landing_pages(account, prop, start, end, with_host=False):
    """Organic search sessions, engaged sessions, and key events per landing page per day.
    with_host adds the hostName dimension (third), for a property that tracks more than one site."""
    rows, offset, limit = [], 0, 100000
    dims = [{"name": "date"}, {"name": "landingPage"}] + ([{"name": "hostName"}] if with_host else [])
    while True:
        data = _call(account, "POST", f"{GA_DATA}/{prop}:runReport", json={
            "dateRanges": [{"startDate": start.isoformat(), "endDate": end.isoformat()}],
            "dimensions": dims,
            "metrics": [{"name": "sessions"}, {"name": "engagedSessions"}, {"name": "keyEvents"}],
            "dimensionFilter": {"filter": {"fieldName": "sessionDefaultChannelGroup",
                                           "stringFilter": {"value": "Organic Search"}}},
            "limit": limit, "offset": offset,
        })
        batch = data.get("rows", [])
        rows.extend(batch)
        total = data.get("rowCount", 0)
        offset += limit
        if not batch or offset >= total:
            return rows


# ---------------------------------------------------------------- Google's view of single pages

INSPECT = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
PAGESPEED = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"


class QuotaError(GoogleError):
    """Google's daily or per-minute limit was hit: stop for now and pick up next run."""


def inspect_url(account, prop, url):
    """Search Console URL Inspection: is this page in Google's index, and what did Google see? 2,000 a day per property."""
    with _http() as h:
        r = h.post(INSPECT, headers={"Authorization": f"Bearer {access_token(account)}"},
                   json={"inspectionUrl": url, "siteUrl": prop, "languageCode": "en-US"})
    if r.status_code == 429:
        raise QuotaError("Search Console's daily URL inspection limit was reached. The rest are checked next run.")
    if r.status_code == 403:
        raise GoogleError(f"This Google account can't inspect URLs in {prop}. {r.text[:200]}")
    if r.status_code >= 400:
        raise GoogleError(f"URL inspection error {r.status_code}: {r.text[:300]}")
    res = r.json().get("inspectionResult", {}).get("indexStatusResult", {})
    return {
        "verdict": res.get("verdict", ""), "coverage": res.get("coverageState", ""),
        "fetch": res.get("pageFetchState", ""), "indexing": res.get("indexingState", ""),
        "google_canonical": res.get("googleCanonical", ""), "user_canonical": res.get("userCanonical", ""),
        "last_crawl": res.get("lastCrawlTime", ""),
    }


def pagespeed(url, key=""):
    """Mobile PageSpeed Insights: real-visitor Core Web Vitals (when Google has enough visits) plus a lab score."""
    params = {"url": url, "strategy": "mobile", "category": "performance"}
    if key:
        params["key"] = key
    with httpx.Client(timeout=120, transport=TRANSPORT) as h:
        r = h.get(PAGESPEED, params=params)
    if r.status_code == 429:
        raise QuotaError("PageSpeed Insights is rate limited. Add a free PageSpeed API key in Settings for a higher limit.")
    if r.status_code >= 400:
        try:
            msg = r.json().get("error", {}).get("message", "")
        except ValueError:
            msg = r.text[:200]
        raise GoogleError(f"PageSpeed Insights couldn't test {url}: {msg[:300]}")
    data = r.json()
    lh = data.get("lighthouseResult", {})
    audits = lh.get("audits", {})
    score = (lh.get("categories", {}).get("performance", {}) or {}).get("score")
    field = data.get("loadingExperience", {}) or {}
    metrics = field.get("metrics", {}) or {}

    def pct(name):
        m = metrics.get(name) or {}
        return m.get("percentile")

    lcp, inp, cls = pct("LARGEST_CONTENTFUL_PAINT_MS"), pct("INTERACTION_TO_NEXT_PAINT"), pct("CUMULATIVE_LAYOUT_SHIFT_SCORE")
    if lcp is None:  # no real-visitor data: fall back to the lab test
        lcp = (audits.get("largest-contentful-paint") or {}).get("numericValue")
    cls_lab = (audits.get("cumulative-layout-shift") or {}).get("numericValue") if cls is None else None
    opportunities = []
    for a in audits.values():
        if a.get("score") is None or a.get("score") >= 0.9:
            continue
        details = a.get("details") or {}
        saving = details.get("overallSavingsMs") or max((a.get("metricSavings") or {}).values(), default=0) or 0
        if saving >= 150:
            opportunities.append({"title": a.get("title", "")[:150], "ms": int(saving)})
    opportunities.sort(key=lambda o: -o["ms"])
    category = field.get("overall_category", "")
    return {
        "score": round(score * 100) if score is not None else None,
        "field": category if category in ("FAST", "AVERAGE", "SLOW") else "",
        "lcp_ms": int(lcp) if lcp is not None else None,
        "inp_ms": int(inp) if inp is not None else None,
        "cls": round(cls / 100, 3) if cls is not None else (round(cls_lab, 3) if cls_lab is not None else None),
        "opportunities": opportunities[:4],
    }
