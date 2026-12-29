"""Shared plumbing for what visitors use on a client's website (forms, chat, booking).

Every public call names the client by its widget key, which is in the page and so not a secret. What protects the
client is what the endpoints allow: only things any visitor could do, limited per IP, from the client's own sites
(or our hosted pages), with spam checks on anything that becomes a lead.
"""
import hashlib
import json
import re
from urllib.parse import urlparse

from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse

from data.ingest import VID_RE, find_or_create_person, link_visitor
from data.models import Visitor

from .models import SiteWidget

MAX_BODY = 32 * 1024


def widget_for(key):
    return SiteWidget.objects.select_related("client").filter(key=key).first() if key else None


def widget_of(client):
    w, _ = SiteWidget.objects.get_or_create(client=client)
    return w


def hosts(client):
    out = set()
    for s in client.sites.all():
        h = (s.domain or "").lower()
        if h:
            out |= {h, h.removeprefix("www."), "www." + h.removeprefix("www.")}
    return out


def origin_ok(request, client):
    """Calls come from the client's own website or from our hosted pages. Browsers always send Origin on these."""
    origin = request.headers.get("Origin", "")
    if not origin:
        return True  # same-origin GET from our hosted page; POSTs from our pages carry Origin too
    host = (urlparse(origin).hostname or "").lower()
    ours = (urlparse(request.build_absolute_uri("/")).hostname or "").lower()
    return host == ours or host in hosts(client) or (settings.DEBUG and host in ("localhost", "127.0.0.1"))


def cors(resp, request, client=None):
    origin = request.headers.get("Origin", "")
    if origin and (client is None or origin_ok(request, client)):
        resp["Access-Control-Allow-Origin"] = origin
        resp["Vary"] = "Origin"
        resp["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp["Access-Control-Allow-Headers"] = "Content-Type"
        resp["Access-Control-Max-Age"] = "600"
    return resp


def reply(request, data, client=None, status=200):
    return cors(JsonResponse(data, status=status), request, client)


def ip_hash(request):
    ip = request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[0].strip() or request.META.get("REMOTE_ADDR", "")
    return hashlib.sha256(f"{settings.SECRET_KEY}:{ip}".encode()).hexdigest()[:24]


def limited(request, bucket, per_minute):
    """True if this visitor has done `bucket` too often in the last minute."""
    key = f"qrw:{bucket}:{ip_hash(request)}"
    n = cache.get(key, 0) + 1
    cache.set(key, n, 60)
    return n > per_minute


def body(request):
    raw = request.body[:MAX_BODY + 1]
    if len(raw) > MAX_BODY:
        return None
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def visitor(client, vid):
    vid = (vid or "")[:48]
    if not vid or not VID_RE.match(vid) or vid.startswith("a_"):
        return None
    return Visitor.objects.filter(client=client, vid=vid).first()


def person_from(client, email="", phone="", name="", how="form", vid=""):
    v = visitor(client, vid)
    touch = None
    if v:
        touch = {"first_seen": v.first_seen, "first_source": v.first_source, "first_medium": v.first_medium,
                 "first_campaign": v.first_campaign, "first_landing": v.first_landing}
    p = find_or_create_person(client, email, phone, name, how=how, touch=touch)
    if p and v:
        link_visitor(v, p)
    return p


SPAM_WORDS = re.compile(r"\b(viagra|cialis|casino|crypto ?currency|bitcoin|seo services|backlinks|guest post|loan offer|"
                        r"rank your (site|website)|web ?design services|whatsapp me|telegram)\b", re.I)
URLS = re.compile(r"https?://\S+|www\.\S+", re.I)


def looks_spammy(text, filled_trap=False, seconds=None):
    """Bots fill hidden fields, submit instantly, and paste links. People don't."""
    if filled_trap:
        return True
    if seconds is not None and seconds < 2:
        return True
    text = text or ""
    if len(URLS.findall(text)) >= 3 or SPAM_WORDS.search(text):
        return True
    if re.search(r"[Ѐ-ӿ]{6,}", text) and not re.search(r"[a-z]{3,}", text, re.I):
        return True
    return False
