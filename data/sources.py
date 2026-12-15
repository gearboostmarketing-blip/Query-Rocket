"""Where a visit came from: (source, medium), the way marketers read it.

medium is one of: organic, cpc, ai, social, email, referral, direct (or whatever utm_medium says).
"""
from urllib.parse import parse_qs, urlparse

AI = {
    "chatgpt.com": "chatgpt", "chat.openai.com": "chatgpt", "perplexity.ai": "perplexity", "www.perplexity.ai": "perplexity",
    "gemini.google.com": "gemini", "bard.google.com": "gemini", "copilot.microsoft.com": "copilot", "claude.ai": "claude",
    "you.com": "you", "phind.com": "phind", "chat.mistral.ai": "mistral", "meta.ai": "meta-ai", "www.meta.ai": "meta-ai",
}
SEARCH = ("google.", "bing.com", "duckduckgo.com", "search.yahoo.com", "yahoo.com", "ecosia.org", "search.brave.com", "yandex.")
SOCIAL = {
    "facebook.com": "facebook", "m.facebook.com": "facebook", "l.facebook.com": "facebook", "lm.facebook.com": "facebook",
    "instagram.com": "instagram", "l.instagram.com": "instagram", "linkedin.com": "linkedin", "lnkd.in": "linkedin",
    "t.co": "x", "x.com": "x", "twitter.com": "x", "pinterest.com": "pinterest", "youtube.com": "youtube",
    "reddit.com": "reddit", "nextdoor.com": "nextdoor", "tiktok.com": "tiktok",
}
EMAIL_HOSTS = ("mail.google.com", "outlook.live.com", "mail.yahoo.com")


def _host(url):
    try:
        return (urlparse(url).hostname or "").lower().removeprefix("www.") if url else ""
    except ValueError:
        return ""


def _match(host, table):
    for h, name in table.items():
        h = h.removeprefix("www.")
        if host == h or host.endswith("." + h):
            return name
    return ""


def classify(page_url="", referrer="", own_hosts=()):
    """(source, medium, campaign, term) for a landing page and its referrer."""
    q = {}
    try:
        q = {k: v[0] for k, v in parse_qs(urlparse(page_url).query).items() if v}
    except ValueError:
        pass
    campaign, term = q.get("utm_campaign", "")[:120], q.get("utm_term", "")[:120]
    src, med = q.get("utm_source", "").lower()[:80], q.get("utm_medium", "").lower()[:40]
    if src:
        ai = _match(src, AI) or (src if src in AI.values() else "")
        if ai:
            return ai, "ai", campaign, term
        return src, med or "referral", campaign, term
    if q.get("gclid") or q.get("gbraid") or q.get("wbraid"):
        return "google", "cpc", campaign, term
    if q.get("msclkid"):
        return "bing", "cpc", campaign, term
    host = _host(referrer)
    own = {h.lower().removeprefix("www.") for h in own_hosts}
    if not host or host in own:
        if q.get("fbclid"):
            return "facebook", "social", campaign, term
        return "direct", "direct", campaign, term
    ai = _match(host, AI)
    if ai:
        return ai, "ai", campaign, term
    if any(host.startswith(s) or ("." + s) in "." + host for s in SEARCH):
        name = host.split(".")[-2] if host.count(".") >= 1 else host
        name = "google" if "google." in host else name
        return name, "organic", campaign, term
    social = _match(host, SOCIAL)
    if social or q.get("fbclid"):
        return social or "facebook", "social", campaign, term
    if host in EMAIL_HOSTS:
        return host.split(".")[0], "email", campaign, term
    return host[:80], "referral", campaign, term


MEDIUM_LABELS = {"organic": "Search", "cpc": "Paid search", "ai": "AI answers", "social": "Social", "email": "Email",
                 "referral": "Other sites", "direct": "Direct"}


def device(ua):
    ua = (ua or "").lower()
    if "ipad" in ua or "tablet" in ua:
        return "tablet"
    if "mobi" in ua or "iphone" in ua or "android" in ua:
        return "mobile"
    return "desktop" if ua else ""


BOT_WORDS = ("bot", "crawl", "spider", "slurp", "headless", "lighthouse", "pagespeed", "preview", "monitor",
             "python-requests", "curl/", "wget", "httpx", "go-http-client", "facebookexternalhit")


def is_bot(ua):
    ua = (ua or "").lower()
    return not ua or any(w in ua for w in BOT_WORDS)
