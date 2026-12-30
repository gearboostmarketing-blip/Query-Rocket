"""Technical fixes worked out by code, no AI: headings, http files, broken structured data, the sitemap, robots.txt and llms.txt.

The WordPress plugin (1.9.0 or newer) makes these changes as the page is sent out and never edits the page itself, so
each one can be rolled back cleanly."""
import json
import re

import httpx
from django.conf import settings

from .models import Fix

PLUGIN = "1.9.0"
OUT_OF_SITEMAP = "Leave it out of the sitemap"
REPAIR = "Repair the code. If it can't be repaired, leave that block out (Google ignores it already)"
# Issue -> the fix that settles it. "http_error" and choices a person makes are handled in coverage.py.
KIND = {"h1_missing": Fix.HEADING, "h1_multiple": Fix.HEADING, "mixed_content": Fix.HTTPS, "schema_invalid": Fix.SCHEMA_CLEAN,
        "redirect_in_sitemap": Fix.SITEMAP_OUT, "robots_blocked_in_sitemap": Fix.SITEMAP_OUT, "llms_missing": Fix.LLMS,
        "ai_bots_blocked": Fix.AI_BOTS}
NOTHING = {
    Fix.HEADING: "There's no heading on this page that could be the main one. Add one in the page builder.",
    Fix.HTTPS: "These files don't load over https, so changing the address would break them. Upload them to this site and use those copies.",
}


def _missing_page(page):
    return page.status_code in (404, 410) and page.in_sitemap


def possible(page, kind):
    if kind in (Fix.HEADING, Fix.HTTPS, Fix.SCHEMA_CLEAN):
        return page.is_ok and not page.redirect_to and "?" not in page.url
    return kind != Fix.SITEMAP_OUT or page.path != "/"


def candidates(site, pages, codes_by_page):
    """(page, kind, target, old value, issue) for every technical issue on these pages."""
    for pid, codes in codes_by_page.items():
        page = pages.get(pid)
        if not page or page.pinned:
            continue
        for code in sorted(codes & set(KIND)):
            kind = KIND[code]
            if not possible(page, kind):
                continue
            yield page, kind, "", _old(site, page, code), code
        if "http_error" in codes and _missing_page(page) and page.path != "/":
            yield page, Fix.SITEMAP_OUT, "", "Listed in the sitemap, but the page is missing", "http_error"


def _old(site, page, code):
    return {"h1_missing": "No main heading", "h1_multiple": "\n".join(page.h1s or []), "mixed_content": "\n".join(page.mixed_content or []),
            "schema_invalid": "Structured data with a typing mistake in it",
            "redirect_in_sitemap": f"Listed in the sitemap, but it redirects to {page.redirect_to}",
            "robots_blocked_in_sitemap": "Listed in the sitemap, but robots.txt blocks it", "llms_missing": "No llms.txt",
            "ai_bots_blocked": "Blocked: " + ", ".join((site.tech or {}).get("ai_bots_blocked") or [])}[code]


def main_heading(page):
    """The heading that says what the page is about: the one closest to its title, or the first."""
    from .fixer import _words
    options = [" ".join(h["text"].split()) for h in page.headings or [] if h.get("level") in (2, 3) and 3 <= len(h.get("text", "").strip()) <= 120]
    if not options:
        return ""
    title = _words(page.title)
    return max(options, key=lambda t: (len(title & _words(t)), -options.index(t)))


def loads(url):
    """True when a file opens at this address."""
    from . import crawler
    try:
        with httpx.Client(timeout=15, follow_redirects=True, max_redirects=4, transport=crawler.TRANSPORT or crawler.SafeTransport(),
                          headers={"User-Agent": settings.CRAWL_USER_AGENT}) as h, h.stream("GET", url) as r:
            return r.status_code == 200 and r.url.scheme == "https"
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return False


def llms_text(site):
    """A short plain summary of the business and its main pages. Only facts already on the site or in the confirmed profile."""
    p = site.profile if site.profile_confirmed else {}
    home = site.pages.filter(status_code=200).order_by("url").first()
    for page in site.pages.filter(status_code=200, redirect_to=""):
        if page.path == "/":
            home = page
            break
    lines = [f"# {(p or {}).get('business_name') or site.name}", ""]
    if home and home.meta_description:
        lines += [f"> {home.meta_description}", ""]
    contact = [f"- Phone: {p['phone']}"] if p.get("phone") and isinstance(p["phone"], str) else []
    if contact:
        lines += ["## Contact", *contact, ""]
    rank = {"home": 0, "service": 1, "service_location": 2, "location": 2, "product_category": 3, "about": 4, "contact": 4, "faq": 5}
    good = [x for x in site.pages.filter(status_code=200, redirect_to="") if not x.is_noindex and x.title and x.page_type not in ("legal", "utility")
            and (not x.canonical or x.canonical == x.url)]
    good.sort(key=lambda x: (rank.get(x.page_type, 9), -x.inbound_link_count, x.url))
    clean = lambda s: re.sub(r"[\[\]\n\r]+", " ", s).strip()  # noqa: E731
    lines += ["## Pages"] + [f"- [{clean(x.title)}]({x.url})" + (f": {clean(x.meta_description)}" if x.meta_description else "") for x in good[:40]]
    return "\n".join(lines) + "\n" if good else ""


def value(site, page, kind, source):
    """(new value, target for the plugin, why) or None when nothing can be done."""
    if kind == Fix.HEADING:
        if source == "h1_multiple":
            if not page.h1s:
                return None
            return page.h1s[0], "first", f"The page has {len(page.h1s)} main headings. This keeps the first, and the others become second-level headings. Their size may change, so look at the page afterwards."
        text = main_heading(page)
        return (text, "promote", "This heading becomes the page's main one (H1). Its size may change, so look at the page afterwards.") if text else None
    if kind == Fix.HTTPS:
        ok = [u for u in page.mixed_content or [] if u.startswith("http://") and loads("https://" + u[7:])]
        return ("\n".join("https://" + u[7:] for u in ok), "", "Each file was opened over https first to make sure it works.") if ok else None
    if kind == Fix.SCHEMA_CLEAN:
        return REPAIR, "", "Google skips a whole block of structured data when it has a mistake in it."
    if kind == Fix.SITEMAP_OUT:
        return OUT_OF_SITEMAP, "", "A sitemap should only list pages Google can open and show. The page itself doesn't change."
    if kind == Fix.LLMS:
        text = llms_text(site)
        return (text, "", "A plain summary for AI assistants, made from page titles and descriptions already on the site.") if text else None
    if kind == Fix.AI_BOTS:
        bots = (site.tech or {}).get("ai_bots_blocked") or []
        return (", ".join(bots), "", "These crawlers read sites for AI answers. Reject this if the owner blocked them on purpose.") if bots else None
    return None


def payload(fix):
    """What the plugin needs. For http files it's told which addresses to change; the page shows the new ones."""
    if fix.kind == Fix.HTTPS:
        return {"value": "\n".join("http://" + u[8:] for u in fix.new_value.split() if u.startswith("https://"))}
    if fix.kind == Fix.AI_BOTS:
        return {"value": fix.new_value.replace(" ", "")}
    if fix.kind == Fix.HEADING:
        return {"target": "first" if fix.source_issue == "h1_multiple" else "promote"}
    return {}


def verify(fix, client, page_html):
    """Is the change what visitors and Google get now? `page_html` loads the page, `client` opens other addresses."""
    from urllib.parse import urljoin

    from bs4 import BeautifulSoup
    if fix.kind == Fix.SITEMAP_OUT:
        from .crawler import Crawler
        from .plugin_fetch import live_transport
        c = Crawler(fix.site.url, transport=live_transport(fix.site), user_agent=settings.CRAWL_USER_AGENT)
        try:
            listed = c._read_sitemaps(c._load_robots() or None)
        finally:
            c.close()
        return bool(listed) and fix.page.url not in listed
    if fix.kind == Fix.LLMS:
        r = client.get(urljoin(fix.site.url, "/llms.txt"))
        return r.status_code == 200 and r.text.strip().splitlines()[:1] == fix.new_value.strip().splitlines()[:1]
    if fix.kind == Fix.AI_BOTS:
        from .site_tech import blocked_ai_bots
        r = client.get(urljoin(fix.site.url, "/robots.txt"))
        return r.status_code == 200 and not set(blocked_ai_bots(r.text)) & {b.strip() for b in fix.new_value.split(",")}
    html = page_html()
    if html is None:
        return False
    if fix.kind == Fix.HTTPS:
        return not any("http://" + u[8:] in html for u in fix.new_value.split())
    soup = BeautifulSoup(html, "lxml")
    if fix.kind == Fix.HEADING:
        return len(soup.find_all("h1")) == 1
    for tag in soup.find_all("script", type=re.compile("ld\\+json", re.I)):
        try:
            json.loads(tag.string or "")
        except ValueError:
            return False
    return True
