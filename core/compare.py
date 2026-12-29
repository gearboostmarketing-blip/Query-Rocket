"""Put a page beside the three pages above it in Google: how much they say, what they cover, what this page lacks.

Query Rocket opens each page once, as itself, only if that site's robots.txt allows it, and keeps the counts, never the text."""
from urllib import robotparser
from urllib.parse import urljoin, urlparse

import httpx
from django.conf import settings
from django.utils import timezone

from . import crawler, ubersuggest
from .analyzer import bare_host, extract
from .models import Page, QueryStat

MAX_BYTES = 3_000_000
TOP = 3


def best_phrase(page):
    """The search this page is really about: what it's seen for most, or what it was written for."""
    q = QueryStat.objects.filter(site=page.site, url=page.url).order_by("-impressions").values_list("query", flat=True).first()
    return page.rm_focus_keyword or q or page.suggested_focus_query or ""


def _get(h, url):
    with h.stream("GET", url) as r:
        body = b""
        for part in r.iter_bytes():
            body += part
            if len(body) > MAX_BYTES:
                break
        return r.status_code, str(r.url), r.headers.get("content-type", ""), body.decode(r.encoding or "utf-8", "replace")


def _read(url):
    """What one competing page has, or why it couldn't be read."""
    with httpx.Client(timeout=20, transport=crawler.TRANSPORT or crawler.SafeTransport(), follow_redirects=True, max_redirects=5,
                      headers={"User-Agent": settings.CRAWL_USER_AGENT, "Accept": "text/html"}) as h:
        try:
            status, _, _, text = _get(h, urljoin(url, "/robots.txt"))
            robots = robotparser.RobotFileParser()
            robots.parse(text.splitlines() if status == 200 else [])
            if not robots.can_fetch("QueryRocketBot", url):
                return {"error": "This site asks tools not to read it."}
            status, final, kind, text = _get(h, url)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            return {"error": "The page didn't open."}
    if status != 200 or "html" not in kind:
        return {"error": "This site blocks tools from reading it." if status in (401, 403, 429) else "The page didn't open."}
    d = extract(text, final, bare_host(final))
    return {"words": d["word_count"], "sections": sum(1 for x in d["headings"] if x["level"] == 2), "images": d["image_count"],
            "schema": d["schema_types"][:12], "topics": [x["text"][:100] for x in d["headings"] if x["level"] == 2 and x["text"]][:12]}


def run(page, phrase):
    out = {"phrase": phrase, "at": timezone.now().isoformat(), "sites": [], "error": "", "running": ""}
    try:
        place = ubersuggest.place_for(page.site)
        d = ubersuggest.call("serp_analysis", {"keyword": phrase, "locId": place["loc_id"], "limit": 20}, timeout=60)
        mine = bare_host(page.site.url)
        rows = [r for r in d.get("serpEntries") or [] if r.get("type") == "organic" and str(r.get("url", "")).startswith(("http://", "https://"))]
        rows.sort(key=lambda r: ubersuggest._number(r.get("position"), int) or 999)
        us = next((r for r in rows if bare_host(r["url"]) == mine), None)
        out["position"] = ubersuggest._number(us.get("position"), int) if us else None
        out["our_page"] = urlparse(us["url"]).path if us else ""
        for r in [r for r in rows if bare_host(r["url"]) != mine][:TOP]:
            out["sites"].append({"url": r["url"][:800], "domain": bare_host(r["url"]), "title": str(r.get("title") or "")[:200],
                                 "position": ubersuggest._number(r.get("position"), int), **_read(r["url"])})
        if not out["sites"]:
            out["error"] = "Ubersuggest has no results for that search. Try a more common way to say it."
    except ubersuggest.UbersuggestError as exc:
        out["error"] = str(exc)[:300]
    Page.objects.filter(id=page.id).update(comparison=out)
    return len(out["sites"])


def gaps(page):
    """Plain differences between this page and the ones above it. Facts to weigh, not rules: longer isn't better by itself."""
    read = [s for s in (page.comparison or {}).get("sites") or [] if not s.get("error")]
    if not read:
        return []
    mid = lambda k: sorted(s[k] for s in read)[len(read) // 2]  # noqa: E731
    mine = {"words": page.word_count or 0, "sections": sum(1 for h in page.headings or [] if h.get("level") == 2)}
    out = []
    if mid("words") > mine["words"] * 1.4 and mid("words") - mine["words"] > 150:
        out.append(f"They say more: about {mid('words'):,} words, this page has {mine['words']:,}. Look at what they answer that this page doesn't.")
    if mid("sections") >= mine["sections"] + 3:
        out.append(f"They split the page into about {mid('sections')} sections. This one has {mine['sections']}.")
    common = set.intersection(*(set(s["schema"]) for s in read)) - set(page.schema_types or []) - {"(invalid JSON-LD)"}
    if common and len(read) > 1:
        out.append(f"All of them have structured data this page lacks: {', '.join(sorted(common)[:5])}.")
    return out
