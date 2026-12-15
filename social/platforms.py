"""Talking to Meta (Facebook and Instagram), LinkedIn and Google Business Profile over HTTPS.

Each publisher returns (external_id, url) or raises PublishError with the platform's own words.
"""
import re
from urllib.parse import urlencode

import httpx
from django.conf import settings

from core import conf
from core.crypto import decrypt

TRANSPORT = None  # tests swap in httpx.MockTransport


class PublishError(Exception):
    pass


def _http():
    return httpx.Client(timeout=60, transport=TRANSPORT)


def _check(r, who):
    try:
        data = r.json() if r.content else {}
    except ValueError:
        data = {}
    if r.status_code >= 400:
        err = data.get("error") if isinstance(data, dict) else None
        msg = (err.get("message") if isinstance(err, dict) else err) or data.get("message") if isinstance(data, dict) else None
        raise PublishError(f"{who}: {msg or f'HTTP {r.status_code}'}")
    return data


def plain(text):
    """Markdown-ish draft → clean post text (no ## or **)."""
    t = re.sub(r"^#{1,6}\s*", "", text or "", flags=re.M)
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1 \2", t)
    return t.strip()


# ------------------------------------------------------------------ Meta

def graph(path=""):
    return f"https://graph.facebook.com/{settings.GRAPH_VERSION}{path}"


META_SCOPES = "pages_show_list,pages_manage_posts,pages_read_engagement,instagram_basic,instagram_content_publish,business_management"


def meta_auth_url(redirect_uri, state):
    return f"https://www.facebook.com/{settings.GRAPH_VERSION}/dialog/oauth?" + urlencode(
        {"client_id": conf.get("META_APP_ID"), "redirect_uri": redirect_uri, "state": state, "scope": META_SCOPES})


def meta_pages(code, redirect_uri):
    """Exchange the sign-in code for long-lived page tokens. [(page_id, name, page_token, ig_id, ig_username)]."""
    with _http() as h:
        short = _check(h.get(graph("/oauth/access_token"), params={"client_id": conf.get("META_APP_ID"), "client_secret": conf.get("META_APP_SECRET"),
                                                                    "redirect_uri": redirect_uri, "code": code}), "Facebook")["access_token"]
        long = _check(h.get(graph("/oauth/access_token"), params={"grant_type": "fb_exchange_token", "client_id": conf.get("META_APP_ID"),
                                                                   "client_secret": conf.get("META_APP_SECRET"), "fb_exchange_token": short}), "Facebook")["access_token"]
        pages = _check(h.get(graph("/me/accounts"), params={"access_token": long, "fields": "id,name,access_token,instagram_business_account{id,username}"}), "Facebook")
    out = []
    for p in pages.get("data", []):
        ig = p.get("instagram_business_account") or {}
        out.append((p["id"], p.get("name", ""), p.get("access_token", ""), ig.get("id", ""), ig.get("username", "")))
    return out


def publish_facebook(acct, text, link="", image=""):
    token = decrypt(acct.token_enc)
    with _http() as h:
        if image:
            d = _check(h.post(graph(f"/{acct.external_id}/photos"), data={"url": image, "caption": text, "access_token": token}), "Facebook")
            pid = d.get("post_id") or d.get("id", "")
        else:
            data = {"message": text, "access_token": token}
            if link:
                data["link"] = link
            pid = _check(h.post(graph(f"/{acct.external_id}/feed"), data=data), "Facebook").get("id", "")
    return pid, f"https://www.facebook.com/{pid}" if pid else ""


def publish_instagram(acct, text, image):
    if not image:
        raise PublishError("Instagram posts need an image. Add an image link to this post.")
    token = decrypt(acct.token_enc)
    with _http() as h:
        cid = _check(h.post(graph(f"/{acct.external_id}/media"), data={"image_url": image, "caption": text, "access_token": token}), "Instagram")["id"]
        pid = _check(h.post(graph(f"/{acct.external_id}/media_publish"), data={"creation_id": cid, "access_token": token}), "Instagram")["id"]
        link = _check(h.get(graph(f"/{pid}"), params={"fields": "permalink", "access_token": token}), "Instagram").get("permalink", "")
    return pid, link


# ------------------------------------------------------------------ LinkedIn

LI_SCOPES = "openid profile w_member_social w_organization_social r_organization_admin"


def _li_headers(token):
    return {"Authorization": f"Bearer {token}", "Linkedin-Version": settings.LINKEDIN_VERSION, "X-Restli-Protocol-Version": "2.0.0"}


def linkedin_auth_url(redirect_uri, state):
    return "https://www.linkedin.com/oauth/v2/authorization?" + urlencode(
        {"response_type": "code", "client_id": conf.get("LINKEDIN_CLIENT_ID"), "redirect_uri": redirect_uri, "state": state, "scope": LI_SCOPES})


def linkedin_targets(code, redirect_uri):
    """(token, expires_in, [(urn, name)]): the member themselves and the company pages they administer."""
    with _http() as h:
        tok = _check(h.post("https://www.linkedin.com/oauth/v2/accessToken", data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
            "client_id": conf.get("LINKEDIN_CLIENT_ID"), "client_secret": conf.get("LINKEDIN_CLIENT_SECRET")}), "LinkedIn")
        token = tok["access_token"]
        me = _check(h.get("https://api.linkedin.com/v2/userinfo", headers={"Authorization": f"Bearer {token}"}), "LinkedIn")
        targets = [(f"urn:li:person:{me['sub']}", f"{me.get('name', 'Me')} (personal)")]
        try:
            acls = _check(h.get("https://api.linkedin.com/rest/organizationAcls", params={"q": "roleAssignee", "role": "ADMINISTRATOR", "state": "APPROVED"},
                                headers=_li_headers(token)), "LinkedIn")
            for el in acls.get("elements", []):
                urn = el.get("organization", "")
                oid = urn.rsplit(":", 1)[-1]
                org = _check(h.get(f"https://api.linkedin.com/rest/organizations/{oid}", headers=_li_headers(token)), "LinkedIn")
                targets.append((urn, org.get("localizedName", urn)))
        except PublishError:
            pass  # company pages need LinkedIn's Community Management approval; personal posting still works
    return token, tok.get("expires_in", 0), targets


def publish_linkedin(acct, text, link=""):
    token = decrypt(acct.token_enc)
    body = {"author": acct.external_id, "commentary": text[:3000], "visibility": "PUBLIC",
            "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
            "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False}
    if link:
        body["content"] = {"article": {"source": link, "title": text.split("\n")[0][:200]}}
    with _http() as h:
        r = h.post("https://api.linkedin.com/rest/posts", json=body, headers=_li_headers(token))
    _check(r, "LinkedIn")
    pid = r.headers.get("x-restli-id", "")
    return pid, f"https://www.linkedin.com/feed/update/{pid}/" if pid else ""


# ------------------------------------------------------------------ Google Business Profile

def publish_gbp(client, text, link="", image=""):
    from core import google
    from localrocket.models import GbpLink
    gl = GbpLink.objects.filter(client=client).select_related("account").first()
    if not gl or not gl.location_name or not gl.account:
        raise PublishError("Link the client's Google Business Profile first (Local → Google profile).")
    post = {"languageCode": "en-US", "summary": text[:1500], "topicType": "STANDARD"}
    if link:
        post["callToAction"] = {"actionType": "LEARN_MORE", "url": link}
    if image:
        post["media"] = [{"mediaFormat": "PHOTO", "sourceUrl": image}]
    try:
        d = google._call(gl.account, "POST", f"https://mybusiness.googleapis.com/v4/{gl.account_name}/{gl.location_name}/localPosts", json=post)
    except google.GoogleError as exc:
        raise PublishError(f"Google: {exc}")
    return d.get("name", ""), d.get("searchUrl", "")
