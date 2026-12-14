"""Site-wide technical facts read after each crawl: robots.txt (and whether it changed), llms.txt,
AI-crawler rules, the HTTPS certificate, and whether the phone and address appear as plain text.

Stored on Site.tech; checks.py turns them into issues and checklists.py into automatic ticks.
"""
import hashlib
import logging
import re
from urllib.parse import urlparse

import httpx
from django.conf import settings
from django.utils import timezone

log = logging.getLogger(__name__)

AI_BOTS = ["GPTBot", "OAI-SearchBot", "ChatGPT-User", "ClaudeBot", "Claude-SearchBot", "PerplexityBot",
           "Google-Extended", "CCBot", "Applebot-Extended", "Bytespider"]


def _client(site):
    from . import crawler
    from .netguard import SafeTransport
    from .plugin_fetch import live_transport
    return httpx.Client(timeout=20, follow_redirects=True, transport=live_transport(site) or crawler.TRANSPORT or SafeTransport(),
                        headers={"User-Agent": settings.CRAWL_USER_AGENT})


def blocked_ai_bots(robots_text):
    """AI crawlers that robots.txt shuts out of the whole site (Disallow: / in their own group)."""
    groups, agents, rules = [], [], []
    for raw in (robots_text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, val = (x.strip() for x in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if rules:
                groups.append((agents, rules))
                agents, rules = [], []
            agents.append(val.lower())
        elif key in ("disallow", "allow"):
            rules.append((key, val))
    if agents:
        groups.append((agents, rules))
    blocked = []
    for bot in AI_BOTS:
        own = [r for a, r in groups if bot.lower() in a]
        if any(("disallow", "/") in r and ("allow", "/") not in r for r in own):
            blocked.append(bot)
    return blocked


def _digits(s):
    return re.sub(r"\D", "", s or "")


def check_site_tech(site):
    prev = site.tech or {}
    out = {"checked_at": timezone.now().isoformat()}
    root = f"{urlparse(site.url).scheme}://{urlparse(site.url).netloc}"
    try:
        with _client(site) as h:
            r = h.get(root + "/robots.txt")
            robots = r.text[:20000] if r.status_code == 200 and "<html" not in r.text[:500].lower() else ""
            out["robots_found"] = bool(robots)
            l = h.get(root + "/llms.txt")
            out["llms_txt"] = l.status_code == 200 and "<html" not in l.text[:500].lower() and len(l.text.strip()) > 20
    except Exception as exc:
        log.warning("Tech check for %s failed: %s", site.url, exc)
        out["error"] = f"Couldn't read robots.txt or llms.txt ({type(exc).__name__})."
        robots = prev.get("robots_text", "")
        out["robots_found"] = prev.get("robots_found", False)
        out["llms_txt"] = prev.get("llms_txt", False)
    digest = hashlib.sha256(robots.encode()).hexdigest()[:16]
    out["robots_text"] = robots
    out["robots_hash"] = digest
    if prev.get("robots_hash") and prev["robots_hash"] != digest and "error" not in out:
        out["robots_changed_at"] = out["checked_at"]
        out["robots_before"] = prev.get("robots_text", "")[:20000]
    else:
        out["robots_changed_at"] = prev.get("robots_changed_at", "")
        out["robots_before"] = prev.get("robots_before", "")
    out["ai_bots_blocked"] = blocked_ai_bots(robots)

    from .ops import ssl_days_left
    host = urlparse(site.url).hostname or ""
    out["ssl_days"] = ssl_days_left(host) if site.url.startswith("https://") else -1

    # Phone and address as plain text on the homepage, where people, Google and AI agents can all read them.
    p = site.profile or {}
    home = site.pages.filter(url=site.url).first() or site.pages.order_by("url").first()
    text = " ".join([home.content_text, home.footer_text]) if home else ""
    phone = _digits(p.get("phone"))[-10:]
    out["phone_in_text"] = bool(phone) and phone in _digits(text)
    street = (p.get("address") or "").split(",")[0].strip().lower()
    out["address_in_text"] = bool(street) and street in text.lower()
    out["has_phone"], out["has_address"] = bool(phone), bool(street)
    site.tech = out
    site.save(update_fields=["tech"])
    return out
