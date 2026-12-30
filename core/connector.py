"""Talk to the Query Rocket Connector plugin: signed requests, apply, verify, roll back."""
import hashlib
import hmac
import html
import json
import logging
import re
import time
from datetime import timezone as dt_timezone

import httpx
from bs4 import BeautifulSoup
from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import technical
from .analyzer import normalize_url
from .crypto import decrypt
from .models import Fix, Page
from .plugin_release import hub_address

log = logging.getLogger(__name__)
NS = "/query-rocket/v1"
TRANSPORT = None  # tests swap in httpx.MockTransport

from .netguard import SafeTransport  # noqa: E402


class ConnectorError(Exception):
    def __init__(self, message, status=None, data=None):
        super().__init__(message)
        self.status, self.data = status, data or {}


def sign(secret, ts, method, route, body):
    payload = f"{ts}\n{method.upper()}\n{route}\n{hashlib.sha256(body).hexdigest()}"
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def call(site, method, endpoint, payload=None, timeout=60):
    conn = getattr(site, "connector", None)
    secret = decrypt(conn.secret_enc) if conn else ""
    if not secret:
        raise ConnectorError("This site isn't connected to the WordPress plugin.")
    route = NS + endpoint
    body = json.dumps(payload).encode() if payload is not None else b""
    ts = str(int(time.time()))
    headers = {"X-QR-Timestamp": ts, "X-QR-Signature": sign(secret, ts, method, route, body),
               "Content-Type": "application/json", "User-Agent": settings.CRAWL_USER_AGENT}
    # Repeating these is harmless. Anything else (apply, draft, upload) is never sent twice: a slow site may have done it.
    repeatable = method.upper() == "GET" or endpoint in ("/pages", "/fetch", "/status")
    base, moved = site.url.rstrip("/"), 0
    queue = [f"{base}/wp-json{route}", f"{base}/?rest_route={route}"]  # second works without pretty permalinks
    last = None
    with httpx.Client(timeout=timeout, transport=TRANSPORT or SafeTransport(), follow_redirects=False) as h:
        while queue:
            url = queue.pop(0)
            for attempt in range(2):
                try:
                    r = h.request(method, url, content=body or None, headers=headers)
                    break
                except httpx.HTTPError as exc:
                    never_sent = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
                    if attempt or not (repeatable or never_sent):
                        slow = isinstance(exc, httpx.TimeoutException)
                        raise ConnectorError(("The site took too long to answer" if slow else "Couldn't reach the site") + f": {exc}") from exc
            if 300 <= r.status_code < 400:
                better = _moved_base(site, r.headers.get("location", ""), url)
                if better and better != base and moved < 2:  # http to https, or www added or dropped: follow it
                    base, moved = better, moved + 1
                    site.moved_to = better + "/"
                    queue = [f"{base}/wp-json{route}", f"{base}/?rest_route={route}"]
                    continue
                last = ConnectorError(
                    f"The site redirects to {r.headers.get('location', 'another address')}. "
                    "Update this site's homepage URL in Query Rocket to the final address (usually https and with or without www).")
                continue
            try:
                data = r.json()
            except ValueError:
                data = None
            ours = isinstance(data, dict) and str(data.get("code", "")).startswith("qr_")
            if r.status_code == 404 and not ours and queue:
                last = ConnectorError("Plugin endpoint not found. Is Query Rocket Connector installed and active?", 404)
                continue
            if r.status_code >= 400:
                msg = data.get("message") if isinstance(data, dict) else _plain(r.text)
                if r.status_code == 404 and not ours:
                    msg = "Plugin endpoint not found. Is Query Rocket Connector installed and active?"
                elif r.status_code in (401, 403) and not ours and "Bad signature" not in str(msg):
                    msg = f"{msg} (A security plugin or firewall may be blocking the request.)"
                elif "Bad signature" in str(msg):
                    msg = "The connection key doesn't match. Copy it again from Settings → Query Rocket in WordPress and paste it here."
                last = ConnectorError(msg or f"HTTP {r.status_code}", r.status_code, data if isinstance(data, dict) else {})
                if r.status_code == 403 and not ours and queue:
                    continue  # some firewalls only block /wp-json; the other address may get through
                raise last
            if not isinstance(data, dict):
                # "200 OK" with a web page: a cache, a maintenance screen or a bot check answered instead of the plugin.
                last = ConnectorError("The site answered with a web page instead of the plugin. A cache, maintenance mode, "
                                      f"or a bot check is in the way. It said: “{_plain(r.text)}”", r.status_code)
                if queue and repeatable:
                    continue
                raise last
            return data
    raise last


def _plain(text):
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text))).strip()[:160]


def _moved_base(site, location, url):
    """The same site at a slightly different address (https, www). Another website is never followed."""
    from urllib.parse import urljoin, urlparse
    try:
        p = urlparse(urljoin(url, location))
        host, old = (p.hostname or "").lower(), (urlparse(site.url).hostname or "").lower()
    except ValueError:
        return ""
    if p.scheme != "https" or p.port not in (None, 443) or host.removeprefix("www.") != old.removeprefix("www."):
        return ""
    return f"https://{host}{urlparse(site.url).path.rstrip('/')}"


# ---------------------------------------------------------------- connection

def share_update_address(site, status):
    """Tell the plugin (1.8 or newer) where its updates come from. Never turns a working connection red."""
    hub = hub_address()
    if not hub or status.get("update_hub") != "":  # older plugins don't send the key; a set address is locked
        return
    try:
        call(site, "POST", "/updates", {"hub": hub}, timeout=20)
    except ConnectorError as exc:
        log.warning("update address not saved on %s: %s", site.domain, exc)


def test_connection(site):
    conn = site.connector
    try:
        data = call(site, "GET", "/status")
        if not data.get("plugin_version"):
            raise ConnectorError("Something answered, but it wasn't the Query Rocket plugin. Check that it's active, then clear the site's cache.")
        moved = getattr(site, "moved_to", "")
        if moved and moved != site.url:
            site.url = moved
            site.save(update_fields=["url"])
        conn.seo_plugin, conn.plugin_version, conn.wp_version = data.get("seo_plugin", ""), data.get("plugin_version", ""), data.get("wp_version", "")
        conn.builder, conn.builder_allowed_wp = data.get("builder", ""), bool(data.get("builder_allowed"))
        conn.last_ok_at, conn.last_error = timezone.now(), ""
        share_update_address(site, data)
    except ConnectorError as exc:
        conn.last_error = str(exc)
    conn.save()
    return not conn.last_error


def sync_wp_pages(site):
    """Pull the raw Rank Math/Yoast fields for every crawled page."""
    if not getattr(site, "connector", None) or not site.connector.is_connected:
        return 0
    pages = {p.url: p for p in site.pages.filter(status_code=200, redirect_to="")}
    urls, n = list(pages), 0
    for i in range(0, len(urls), 200):
        data = call(site, "POST", "/pages", {"urls": urls[i:i + 200]}, timeout=120)
        now = timezone.now()
        for row in data.get("pages", []):
            p = pages.get(normalize_url(row.get("url", "")) or row.get("url"))
            if not p or not row.get("supported"):
                continue
            p.wp_object = row.get("object", "")[:60]
            mod = row.get("modified_gmt")
            p.wp_modified_at = timezone.make_aware(parse_datetime(mod), dt_timezone.utc) if mod and parse_datetime(mod) else None
            p.rm_title_raw = row.get("title_raw", "")
            p.rm_description_raw = row.get("description_raw", "")
            p.rm_focus_keyword = row.get("focus_keyword", "")[:300]
            p.wp_synced_at = now
            n += 1
        Page.objects.bulk_update([pages[u] for u in urls[i:i + 200] if pages[u].wp_synced_at],
                                 ["wp_object", "wp_modified_at", "rm_title_raw", "rm_description_raw", "rm_focus_keyword", "wp_synced_at"])
    return n


# ---------------------------------------------------------------- apply / verify / rollback

EXPECTED_FIELD = {Fix.TITLE: "rm_title_raw", Fix.META: "rm_description_raw", Fix.FOCUS: "rm_focus_keyword"}


def builder_enabled(site):
    """Oxygen edits need: the WordPress switch, the hub switch, and an unlocked track record on alt text fixes."""
    from .outcomes import trust
    conn = getattr(site, "connector", None)
    return bool(conn and conn.builder_active and trust(Fix.ALT)["unlocked"])


def send_waiting(site):
    """Send fixes you approved before the plugin was connected, and retry any stuck mid-apply."""
    from datetime import timedelta
    if not getattr(site, "connector", None) or not site.connector.is_connected:
        return 0
    stuck = timezone.now() - timedelta(hours=1)
    n = 0
    for fix in site.fixes.filter(status=Fix.APPROVED) | site.fixes.filter(status=Fix.APPLYING, decided_at__lt=stuck):
        fix.status = Fix.APPROVED
        if queue_apply(fix):
            n += 1
    return n


def queue_apply(fix):
    conn = getattr(fix.site, "connector", None)
    if not conn or not conn.is_connected:
        return False
    fix.status = Fix.APPLYING
    fix.save(update_fields=["status"])
    from .tasks_apply import apply_fix
    apply_fix.delay(fix.id)
    return True


PLUGIN_13 = "1.3.0"
PLUGIN_19 = technical.PLUGIN


def _plugin_at_least(site, version):
    """True when the site's plugin is connected and at least this version. Sites with no plugin are simply False."""
    from packaging.version import InvalidVersion, Version
    conn = getattr(site, "connector", None) if site else None
    if conn is None:
        return False
    try:
        return Version(conn.plugin_version or "0") >= Version(version)
    except InvalidVersion:
        return False


def apply(fix):
    page = fix.page
    if fix.kind in Fix.NEEDS_PLUGIN_13 and not _plugin_at_least(fix.site, PLUGIN_13):
        raise ConnectorError(f"{fix.get_kind_display()} fixes need the Query Rocket plugin {PLUGIN_13} or newer on this site. "
                             f"It has {fix.site.connector.plugin_version or 'an older version'}. Update the plugin, then approve again.")
    if fix.kind in Fix.NEEDS_PLUGIN_19 and not _plugin_at_least(fix.site, PLUGIN_19):
        raise ConnectorError(f"This fix needs the Query Rocket plugin {PLUGIN_19} or newer on this site. "
                             f"It has {fix.site.connector.plugin_version or 'an older version'}. Update it on the WordPress Plugins screen, then try again.")
    payload = {"fix_id": str(fix.id), "kind": fix.kind, "url": page.url, "value": fix.new_value, "target": fix.target}
    if fix.kind in Fix.TECHNICAL:
        payload.update(technical.payload(fix))
    if fix.kind == Fix.REDIRECT or fix.kind in Fix.TECHNICAL:
        # The page itself isn't edited (or is missing), so there's nothing in WordPress to read first.
        data = call(fix.site, "POST", "/apply", payload)
        fix.change_id = str(data.get("change_id", ""))
        fix.status, fix.applied_at, fix.error = Fix.APPLIED, timezone.now(), ""
        fix.save(update_fields=["change_id", "status", "applied_at", "error"])
        return data
    # Re-read the live raw fields first so we never overwrite a human's edit.
    info = call(fix.site, "POST", "/pages", {"urls": [page.url]})["pages"][0]
    if not info.get("supported"):
        raise ConnectorError("WordPress couldn't match this URL to a post, page, or category.")
    if fix.kind in (Fix.ALT, Fix.LINK, Fix.REDIRECTED_LINK) and builder_enabled(fix.site):
        payload["allow_builder"] = True
    if fix.kind in EXPECTED_FIELD:
        # Compare against what Query Rocket read when it proposed the fix, not what's there now:
        # if a person edited the field since, WordPress refuses the change (409) instead of overwriting them.
        attr = EXPECTED_FIELD[fix.kind]
        key = {"rm_title_raw": "title_raw", "rm_description_raw": "description_raw", "rm_focus_keyword": "focus_keyword"}[attr]
        expected = getattr(page, attr) if page.wp_synced_at else info.get(key, "")
        payload["expected_old"] = expected
        fix.baseline = {**fix.baseline, "raw_before": expected}
    data = call(fix.site, "POST", "/apply", payload)
    fix.change_id = str(data.get("change_id", ""))
    fix.status, fix.applied_at, fix.error = Fix.APPLIED, timezone.now(), ""
    fix.save(update_fields=["change_id", "status", "applied_at", "error", "baseline"])
    if fix.kind in EXPECTED_FIELD:
        # We know what's there now. Without this the next fix to the same field looks like someone else's edit.
        setattr(page, EXPECTED_FIELD[fix.kind], fix.new_value)
        page.save(update_fields=[EXPECTED_FIELD[fix.kind]])
    return data


_SAME = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201a": "'", "\u2032": "'", "\u201c": '"', "\u201d": '"', "\u2033": '"',
                       "\u2013": "-", "\u2014": "-", "\u2011": "-", "\u00a0": " ", "\u200b": None})


def same_text(s):
    """Text as a reader sees it. WordPress turns ' into \u2019 and - into \u2013 when it prints a page, which isn't a different title."""
    s = html.unescape(html.unescape(s or "")).translate(_SAME).replace("...", "\u2026")
    return re.sub(r"-+", "-", re.sub(r"\s+", " ", s)).strip().lower()


def verify(fix):
    """Fetch the live page (cache-busted) and confirm the change is what visitors and Google see."""
    if fix.kind == Fix.FOCUS:
        info = call(fix.site, "POST", "/pages", {"urls": [fix.page.url]})["pages"][0]
        return fix.new_value.lower() in (info.get("focus_keyword") or "").lower()
    from .plugin_fetch import live_transport
    if fix.kind == Fix.REDIRECT:
        # Ask for the old address without following redirects: it should answer 301 to the chosen page.
        with httpx.Client(timeout=60, transport=live_transport(fix.site) or TRANSPORT or SafeTransport(), follow_redirects=False,
                          headers={"User-Agent": settings.CRAWL_USER_AGENT, "Cache-Control": "no-cache"}) as h:
            r = h.get(fix.page.url)
        loc = r.headers.get("location", "")
        return r.status_code in (301, 308) and bool(loc) and normalize_url(loc, fix.page.url) == normalize_url(fix.new_value)
    url = fix.page.url + ("&" if "?" in fix.page.url else "?") + f"qr_verify={int(time.time())}"
    if fix.kind in Fix.TECHNICAL:
        with httpx.Client(timeout=60, transport=live_transport(fix.site) or TRANSPORT or SafeTransport(), follow_redirects=True,
                          headers={"User-Agent": settings.CRAWL_USER_AGENT, "Cache-Control": "no-cache"}) as h:
            def page_html():
                r = h.get(url)
                return r.text if r.status_code == 200 else None
            return technical.verify(fix, h, page_html)
    # Load the page the same way crawls do, so a firewall that blocks the hub doesn't make every fix look failed.
    with httpx.Client(timeout=60, transport=live_transport(fix.site) or TRANSPORT or SafeTransport(), follow_redirects=True,
                      headers={"User-Agent": settings.CRAWL_USER_AGENT, "Cache-Control": "no-cache"}) as h:
        r = h.get(url)
    if r.status_code != 200:
        return False
    soup = BeautifulSoup(r.text, "lxml")
    norm = same_text
    if fix.kind == Fix.TITLE:
        return bool(soup.title) and norm(fix.new_value) in norm(soup.title.get_text())
    if fix.kind == Fix.META:
        tag = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
        return bool(tag) and norm(tag.get("content")) == norm(fix.new_value)
    if fix.kind == Fix.ALT:
        base = re.sub(r"-\d+x\d+(?=\.\w+$)", "", fix.target.split("?")[0])
        tail = base.split("/", 3)[-1]
        found = []
        for img in soup.find_all("img"):
            for attr in ("src", "data-src", "data-lazy-src", "data-original"):
                src = re.sub(r"-\d+x\d+(?=\.\w+$)", "", (img.get(attr) or "").split("?")[0])
                if src and (src == base or src.endswith(tail)):
                    found.append(norm(img.get("alt")) == norm(fix.new_value))
                    break
        return any(found)  # the same photo can appear twice; a logo in the header may keep its own text
    if fix.kind == Fix.SCHEMA:
        want = json.loads(fix.new_value)
        for tag in soup.find_all("script", type=re.compile("ld\\+json", re.I)):
            try:
                data = json.loads(tag.string or "")
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("name") == want.get("name") and data.get("@type") == want.get("@type"):
                return True
        return False
    if fix.kind in (Fix.NOINDEX, Fix.INDEX):
        tag = soup.find("meta", attrs={"name": re.compile("^(robots|googlebot)$", re.I)})
        hidden = "noindex" in (r.headers.get("x-robots-tag", "") + " " + ((tag.get("content") if tag else "") or "")).lower()
        return hidden == (fix.kind == Fix.NOINDEX)
    if fix.kind in (Fix.LINK, Fix.REDIRECTED_LINK):
        hrefs = {normalize_url(a["href"], fix.page.url) for a in soup.find_all("a", href=True)}
        gone = normalize_url(fix.target) not in hrefs
        return gone and (fix.new_value == "REMOVE" or normalize_url(fix.new_value) in hrefs)
    if fix.kind == Fix.INTERNAL_LINK:
        want = normalize_url(fix.target)
        return any(normalize_url(a["href"], fix.page.url) == want and norm(fix.new_value) in norm(a.get_text(" "))
                   for a in soup.find_all("a", href=True))
    if fix.kind == Fix.CANONICAL:
        tag = soup.find("link", rel=lambda v: v and "canonical" in (v if isinstance(v, list) else [v]))
        return bool(tag and tag.get("href")) and normalize_url(tag["href"], fix.page.url) == normalize_url(fix.new_value)
    return False


def rollback_fix(fix, reason=""):
    if not fix.change_id:
        raise ConnectorError("No change record for this fix.")
    call(fix.site, "POST", "/rollback", {"change_id": int(fix.change_id)})
    fix.status = Fix.REVERTED
    fix.error = reason
    fix.save(update_fields=["status", "error"])
    if fix.kind in EXPECTED_FIELD and "raw_before" in (fix.baseline or {}):
        setattr(fix.page, EXPECTED_FIELD[fix.kind], fix.baseline["raw_before"])
        fix.page.save(update_fields=[EXPECTED_FIELD[fix.kind]])
    from .tasks import refresh_page
    refresh_page.apply_async(args=[fix.page_id], countdown=20)
