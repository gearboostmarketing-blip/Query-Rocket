"""Read rankings, keyword ideas and AI visibility from Ubersuggest, using the agency's own account.

Ubersuggest has no ordinary API. It has an official connector (MCP) that signs in with OAuth and uses the plan's normal
limits, so this file is a small client for that. Only these tools are ever called, and none of them changes the account:
"""
import base64
import hashlib
import html
import json
import logging
import secrets
from datetime import date, timedelta
from urllib.parse import urlencode

import httpx
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date

from .crypto import decrypt, encrypt
from .models import KeywordPosition, Site, TrackedKeyword, UbersuggestAccount, UbersuggestLink

log = logging.getLogger(__name__)
READ_TOOLS = {"list_projects", "project_position_info", "keyword_suggestions", "brand_visibility_overview",
              "backlinks_overview", "linking_domains", "backlink_opportunity", "serp_analysis"}
HOST = "https://ubersuggest-mcp.neilpatelapi.com"
SCOPES = "profile projects keywords domain serp backlinks utility"
PROTOCOL = "2025-06-18"
TRANSPORT = None  # tests swap in httpx.MockTransport
SOURCE = "ubersuggest"


class UbersuggestError(Exception):
    pass


class SignInNeeded(UbersuggestError):
    """The saved sign-in no longer works. A person has to connect again."""


def redirect_uri():
    return f"https://{settings.DOMAIN}/ubersuggest/callback/" if settings.DOMAIN else "http://127.0.0.1:8000/ubersuggest/callback/"


def account():
    return UbersuggestAccount.objects.first()


def _http(timeout=60):
    return httpx.Client(timeout=timeout, transport=TRANSPORT, follow_redirects=False)


def _send(h, method, url, **kw):
    try:
        return h.request(method, url, **kw)
    except httpx.TimeoutException as exc:
        raise UbersuggestError("Ubersuggest took too long to answer. Try again in a few minutes.") from exc
    except httpx.HTTPError as exc:
        raise UbersuggestError(f"Couldn't reach Ubersuggest ({type(exc).__name__}). Try again in a few minutes.") from exc


# ------------------------------------------------------------------ sign-in

def start_sign_in():
    """Register this Query Rocket with Ubersuggest and return (address to send the person to, values to keep in the session)."""
    with _http(20) as h:
        r = _send(h, "POST", f"{HOST}/register", json={
            "client_name": "Query Rocket", "redirect_uris": [redirect_uri()], "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"], "scope": SCOPES})
    client_id = _json(r).get("client_id") if r.status_code in (200, 201) else None
    if not client_id:
        raise UbersuggestError(f"Ubersuggest didn't accept Query Rocket as an app (answer {r.status_code}). {_detail(r)}".strip())
    verifier, state = secrets.token_urlsafe(64), secrets.token_urlsafe(24)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    url = f"{HOST}/authorize?" + urlencode({
        "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri(), "scope": SCOPES, "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256", "resource": f"{HOST}/mcp"})
    return url, {"client_id": client_id, "verifier": verifier, "state": state}


def finish_sign_in(code, kept):
    tokens = _token({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(),
                     "client_id": kept["client_id"], "code_verifier": kept["verifier"], "resource": f"{HOST}/mcp"})
    acct = account() or UbersuggestAccount()
    acct.client_id, acct.connected_at, acct.last_error, acct.signed_out = kept["client_id"], timezone.now(), "", False
    acct.refresh_token_enc = ""
    _keep(acct, tokens)
    acct.save()
    return acct


def _json(r):
    try:
        d = r.json()
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def _detail(r):
    d = _json(r)
    return str(d.get("error_description") or d.get("error") or "")[:200]


def _token(data):
    with _http(20) as h:
        r = _send(h, "POST", f"{HOST}/token", data=data)
    d = _json(r)
    if r.status_code == 200 and d.get("access_token"):
        return d
    if r.status_code in (400, 401) and d.get("error") in ("invalid_grant", "invalid_client", "unauthorized_client"):
        raise SignInNeeded("The Ubersuggest sign-in has ended. Connect it again.")
    raise UbersuggestError(f"Ubersuggest sign-in didn't work (answer {r.status_code}). {_detail(r)}".strip())


def _keep(acct, tokens):
    acct.access_token_enc = encrypt(tokens["access_token"])
    if tokens.get("refresh_token"):  # some servers give a new one each time; the old one then stops working
        acct.refresh_token_enc = encrypt(tokens["refresh_token"])
    try:
        life = int(tokens.get("expires_in") or 3600)
    except (TypeError, ValueError):
        life = 3600
    acct.access_expires_at = timezone.now() + timedelta(seconds=max(life - 60, 30))


def _access_token(rejected=""):
    """A working access token. `rejected` is one Ubersuggest just refused, so it is renewed even if it looks fresh.
    The row is locked while renewing: two workers using the same refresh token would sign each other out."""
    ended = None
    with transaction.atomic():
        acct = UbersuggestAccount.objects.select_for_update().first()
        if not acct or acct.signed_out:
            raise SignInNeeded("Ubersuggest isn't connected.")
        token = decrypt(acct.access_token_enc)
        if token and token != rejected and acct.access_expires_at and acct.access_expires_at > timezone.now():
            return token
        refresh = decrypt(acct.refresh_token_enc)
        try:
            if not refresh:
                raise SignInNeeded("The Ubersuggest sign-in has ended. Connect it again.")
            _keep(acct, _token({"grant_type": "refresh_token", "refresh_token": refresh, "client_id": acct.client_id,
                                "resource": f"{HOST}/mcp"}))
            acct.last_error = ""
        except SignInNeeded as exc:
            acct.signed_out, acct.last_error, ended = True, str(exc), exc
        acct.save()
        token = decrypt(acct.access_token_enc)
    if ended:
        raise ended
    return token


# ------------------------------------------------------------------ calling a tool

def _rpc_result(r, want_id):
    """The answer to our request, from plain JSON or from an event stream."""
    if "text/event-stream" in r.headers.get("content-type", ""):
        for block in r.text.replace("\r\n", "\n").split("\n\n"):
            data = "\n".join(line[5:].lstrip() for line in block.split("\n") if line.startswith("data:"))
            try:
                msg = json.loads(data) if data else None
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("id") == want_id and ("result" in msg or "error" in msg):
                return msg
        raise UbersuggestError("Ubersuggest's answer was cut off. Try again in a few minutes.")
    return _json(r)


def _payload(result):
    """Tools answer with JSON as text, sometimes with a sentence in front of it."""
    if isinstance(result.get("structuredContent"), dict):
        return result["structuredContent"]
    text = "\n".join(c.get("text", "") for c in result.get("content") or [] if isinstance(c, dict) and c.get("type") == "text")
    if result.get("isError"):
        raise UbersuggestError(f"Ubersuggest said: {text.strip()[:300] or 'something went wrong'}")
    start = text.find("{")
    try:
        return json.JSONDecoder().raw_decode(text[start:])[0] if start >= 0 else {}
    except ValueError as exc:
        raise UbersuggestError("Ubersuggest sent an answer Query Rocket can't read.") from exc


def call(tool, args=None, timeout=60):
    if tool not in READ_TOOLS:
        raise ValueError(f"{tool} is not one of the read-only tools")
    token = _access_token()
    try:
        return _call(token, tool, args or {}, timeout)
    except _Refused:
        try:
            return _call(_access_token(rejected=token), tool, args or {}, timeout)
        except _Refused as exc:
            raise UbersuggestError("Ubersuggest refused the request even with a fresh sign-in. Connect it again if this keeps happening.") from exc


class _Refused(Exception):
    pass


def _call(token, tool, args, timeout):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"}
    with _http(timeout) as h:
        def post(body):
            r = _send(h, "POST", f"{HOST}/mcp", json={"jsonrpc": "2.0", **body}, headers=headers)
            if r.status_code == 401:
                raise _Refused
            if r.status_code == 429:
                raise UbersuggestError("Ubersuggest's limit is used up for now. It frees up tomorrow.")
            if r.status_code >= 400:
                raise UbersuggestError(f"Ubersuggest answered with error {r.status_code}. {_detail(r)}".strip())
            return r
        r = post({"id": 1, "method": "initialize", "params": {
            "protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "Query Rocket", "version": "1.0"}}})
        hello = _rpc_result(r, 1)
        if "result" not in hello:
            raise UbersuggestError("Ubersuggest didn't start the connection. Try again in a few minutes.")
        headers["MCP-Protocol-Version"] = (hello["result"] or {}).get("protocolVersion") or PROTOCOL
        if r.headers.get("mcp-session-id"):
            headers["Mcp-Session-Id"] = r.headers["mcp-session-id"]
        post({"method": "notifications/initialized"})
        msg = _rpc_result(post({"id": 2, "method": "tools/call", "params": {"name": tool, "arguments": args}}), 2)
    if msg.get("error"):
        raise UbersuggestError(f"Ubersuggest said: {str(msg['error'].get('message', ''))[:300]}")
    return _payload(msg.get("result") or {})


# ------------------------------------------------------------------ projects

def _host(domain):
    return str(domain or "").lower().strip().removeprefix("www.").strip("/")


def refresh_projects():
    """Save the account's project list, and link every site whose address matches one exactly."""
    data = call("list_projects")
    rows = [{"id": str(p["id"]), "domain": _host(p.get("domain")), "title": html.unescape(p.get("title") or p.get("domain") or ""),
             "whole_site": not p.get("subpath"), "brand": bool(p.get("has_brand")),
             "keywords": len(p.get("keywords") or []),
             "competitors": [_host(d) for d in (p.get("competitors") or []) if isinstance(d, str) and "." in d][:5],
             "locations": [{"lang": x.get("lang") or "en", "loc_id": x.get("loc_id")} for x in p.get("locations") or [] if x.get("loc_id")]}
            for p in data.get("projects") or [] if p.get("id")]
    acct = account()
    acct.projects, acct.last_error = rows, ""
    acct.save(update_fields=["projects", "last_error"])
    linked = set(UbersuggestLink.objects.values_list("site_id", flat=True))
    by_host = {p["domain"]: p for p in rows if p["whole_site"]}
    new = []
    for site in Site.objects.exclude(id__in=linked):
        p = by_host.get(_host(site.domain))
        if p:
            new.append(UbersuggestLink.objects.create(site=site, project_id=p["id"]))
    return new


def project(link):
    acct = account()
    return next((p for p in (acct.projects if acct else []) if p["id"] == link.project_id), None)


# ------------------------------------------------------------------ rankings

def _number(v, kind=float):
    try:
        return kind(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def save_rankings(site, report, seen_at):
    """Store one location's report. Returns the ids of the keywords in it."""
    ids = []
    for row in report.get("keywords") or []:
        phrase, loc = str(row.get("keyword") or "").strip()[:200], _number(row.get("loc_id"), int)
        if not phrase or loc is None:
            continue
        new, old = row.get("new_position") or {}, row.get("old_position") or {}
        settled = bool(row.get("new_position")) and row.get("status") == "ok"
        # "ok" with no position means a real answer: not in the top 100. No position object means Ubersuggest isn't sure yet.
        state = (TrackedKeyword.RANKED if _number(new.get("position"), int) else TrackedKeyword.NOT_RANKED) if settled else (
            TrackedKeyword.PENDING if row.get("status") == "pending" else TrackedKeyword.UNSETTLED)
        kw, _ = TrackedKeyword.objects.update_or_create(
            site=site, source=SOURCE, keyword=phrase, loc_id=loc, language=str(row.get("language") or "en")[:10],
            defaults={"volume": _number(row.get("volume"), int), "difficulty": _number(row.get("sd"), int), "state": state,
                      "position": _number(new.get("position"), int), "previous": _number(old.get("position"), int),
                      "previous_known": bool(row.get("old_position")), "url": str(new.get("url") or "")[:500],
                      "checked_on": parse_date(str(new.get("date") or row.get("last_checked_on") or "")[:10]), "seen_at": seen_at})
        ids.append(kw.id)
        for p in (old, new):
            day = parse_date(str(p.get("date") or "")[:10])
            if day:
                KeywordPosition.objects.update_or_create(keyword=kw, date=day, defaults={"position": _number(p.get("position"), int)})
    return ids


def sync_link(link):
    """Pull one site's rankings and AI visibility. Old numbers stay on screen if anything fails."""
    p = project(link)
    if not p:
        raise UbersuggestError("That project is no longer in the Ubersuggest account. Pick another one.")
    now, today, ids, upcoming, finished = timezone.now(), date.today(), [], [], True
    for place in p["locations"]:
        report = call("project_position_info", {
            "project_id": link.project_id, "startDate": str(today - timedelta(days=30)), "endDate": str(today),
            "locId": place["loc_id"], "language": place["lang"]})
        if not isinstance(report.get("keywords"), list):
            raise UbersuggestError("Ubersuggest sent no keyword list. Try again later.")
        ids += save_rankings(link.site, report, now)
        finished = finished and report.get("done") is not False
        day = parse_date(str(report.get("next_update") or "")[:10])
        if day:
            upcoming.append(day)
    if finished and p["locations"]:  # keywords taken off the list in Ubersuggest
        TrackedKeyword.objects.filter(site=link.site, source=SOURCE).exclude(id__in=ids).delete()
    link.next_update = min(upcoming) if finished and upcoming else None
    link.last_synced_at, link.last_error = now, ""
    if p["brand"]:
        try:
            link.ai = ai_summary(call("brand_visibility_overview", {"project_id": link.project_id}))
        except SignInNeeded:
            raise
        except UbersuggestError as exc:  # rankings are saved either way
            link.last_error = f"Rankings are up to date, but AI visibility didn't load: {exc}"
    link.save(update_fields=["next_update", "last_synced_at", "last_error", "ai"])
    return len(ids)


def ai_summary(d):
    o = d.get("overview") or {}
    if not o.get("total_answers"):
        return {}
    names = {"openai": "ChatGPT", "gemini": "Gemini", "google_aio": "Google AI Overviews"}
    pct = lambda row: (row.get("visibility_percentage") or {}).get("current") or 0  # noqa: E731
    return {
        "seen": round((o.get("user_brand_visibility_percentage") or {}).get("current") or 0, 1),
        "mentions": o.get("user_brand_total_mentions") or 0, "answers": o["total_answers"], "questions": o.get("total_prompts") or 0,
        "as_of": (o.get("last_cycle") or {}).get("date") or "",
        "engines": [{"name": names.get(r.get("provider"), r.get("provider")), "seen": round(pct(r), 1)}
                    for r in o.get("user_brand_by_provider") or []],
        "others": [{"name": b.get("brand"), "seen": round(b.get("visibility") or 0, 1)}
                   for b in sorted(d.get("brand_aggregations") or [], key=lambda b: -(b.get("visibility") or 0))
                   if not b.get("is_user_brand") and b.get("visibility")][:5],
    }


# ------------------------------------------------------------------ keyword ideas

def place_for(site):
    """Where this site's keywords are checked from. The United States when nothing is set."""
    link = UbersuggestLink.objects.filter(site=site).first()
    p = project(link) if link else None
    return ((p["locations"] or [None])[0] if p else None) or {"loc_id": 2840, "lang": "en"}


def ideas(site, phrase, limit=50):
    """Related keywords. Uses one of the plan's daily searches."""
    place = place_for(site)
    d = call("keyword_suggestions", {"keywords": [phrase], "locId": place["loc_id"], "language": place["lang"]}, timeout=45)
    have = {k.keyword.lower() for k in TrackedKeyword.objects.filter(site=site)}
    rows, seen = [], set()
    for r in (d.get("searched_keywords") or []) + (d.get("results") or []):
        k = str(r.get("keyword") or "").strip()
        if k and k.lower() not in seen:
            seen.add(k.lower())
            rows.append({"keyword": k, "volume": _number(r.get("volume"), int), "difficulty": _number(r.get("sd"), int),
                         "cpc": _number(r.get("cpcDollars")), "tracked": k.lower() in have})
    return rows[:limit]
