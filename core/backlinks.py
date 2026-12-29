"""Sites that link to a client, read weekly from Ubersuggest, with link-farm spam taken out.

Most of what link tools report for a small business is spam: networks of throwaway sites publishing the same page. Those links
don't help, can't be won, and often show a high authority, so they're counted here but never listed as something to act on."""
import re
import time
from collections import Counter
from urllib.parse import urlparse

from django.utils import timezone

from . import ubersuggest

POLL_SECONDS, POLL_TIMES = 10, 12
FARM_PATH = re.compile(r"/all/\d+/\d+\.html|/(?:backlinks?|seo-links?|pbn)[-/]", re.I)
FARM_WORDS = re.compile(r"\bpbn\b|buy (?:quality |cheap )?backlinks|premium backlinks|backlink (?:service|package)|boost your (?:google )?rank|"
                        r"casino|slot gacor|judi|togel|viagra|cialis|escort|porn|essay writing service", re.I)


def _root(url):
    h = (urlparse(url if "//" in str(url) else f"//{url}").hostname or "").removeprefix("www.")
    return h


def _repeated_paths(urls):
    """Paths that sit on several different sites: the mark of one network publishing the same page everywhere."""
    seen = {}
    for u in urls:
        path = urlparse(u or "").path
        if len(path) > 8:
            seen.setdefault(path, set()).add(_root(u))
    return {p for p, hosts in seen.items() if len(hosts) > 1}


def is_spam(url, words="", repeated=()):
    return bool(FARM_PATH.search(url or "") or FARM_WORDS.search(f"{url} {words}") or urlparse(url or "").path in repeated)


def _wait(tool, args, key):
    """Some answers take Ubersuggest a while to prepare: it says done: false until they're ready."""
    for n in range(POLL_TIMES):
        d = ubersuggest.call(tool, args)
        if d.get("done") is not False:
            return d.get(key) or []
        if n + 1 < POLL_TIMES:
            time.sleep(POLL_SECONDS)
    raise ubersuggest.UbersuggestError("Ubersuggest is still collecting links for this site. It's tried again tomorrow.")


def _safe(url):
    return url if str(url).startswith(("http://", "https://")) else ""


def sync(link):
    p = ubersuggest.project(link)
    if not p:
        raise ubersuggest.UbersuggestError("That project is no longer in the Ubersuggest account. Pick another one.")
    domain, out, spam = ubersuggest._host(link.site.domain), {}, 0
    o = ubersuggest.call("backlinks_overview", {"domain": domain})
    out["authority"], out["sites"], out["total"] = (ubersuggest._number(o.get(k), int) for k in ("domainAuthority", "refDomains", "backlinks"))
    for which in ("new", "lost"):
        rows = _wait("linking_domains", {"domain": domain, "filter_by": which, "limit": 100}, "linking_domains")
        repeated, keep = _repeated_paths([r.get("url_from") for r in rows]), []
        for r in rows:
            words = f"{r.get('title') or ''} {r.get('anchor') or ''}"
            if is_spam(r.get("url_from"), words, repeated):
                spam += which == "new"
                continue
            keep.append({"site": str(r.get("root_domain") or _root(r.get("url_from")))[:200], "url": _safe(str(r.get("url_from") or ""))[:800],
                         "to": urlparse(str(r.get("url_to") or "")).path[:300] or "/", "words": str(r.get("anchor") or "")[:120],
                         "authority": ubersuggest._number(r.get("domain_authority"), int), "counts": not r.get("nofollow"),
                         "on": str((r.get("date_lost") if which == "lost" else r.get("gained")) or "")[:10]})
        out[which] = sorted(keep, key=lambda r: r["on"], reverse=True)[:30]
    out["spam"], out["worth"], rivals = spam, [], p.get("competitors") or []
    if rivals:
        rows = _wait("backlink_opportunity", {"positive_targets": [{"target": d, "scope": "domain"} for d in rivals],
                                              "negative_targets": [{"target": domain, "scope": "domain"}], "limit": 100}, "backlinks")
        repeated, seen = _repeated_paths([r.get("backlink") for r in rows]), Counter()
        for r in rows:
            url, site = _safe(str(r.get("backlink") or "")), _root(r.get("backlink"))
            if not url or not site or seen[site] or is_spam(url, "", repeated):
                continue
            seen[site] += 1
            to = r.get("competitors_to")
            out["worth"].append({"site": site, "url": url[:800], "authority": ubersuggest._number(r.get("domain_authority"), int),
                                 "rivals": len(to) if isinstance(to, (list, dict)) else 1})
        out["worth"] = sorted(out["worth"], key=lambda r: (-r["rivals"], -(r["authority"] or 0)))[:20]
    link.links, link.links_at, link.links_error = out, timezone.now(), ""
    link.save(update_fields=["links", "links_at", "links_error"])
    return len(out["new"])


def lonely_pages(site, limit=15):
    """Pages meant for Google that few of the site's own pages link to."""
    from .index_speed import _indexable
    return [p for p in _indexable(site).filter(inbound_link_count__lte=1).order_by("inbound_link_count", "url")[:80] if p.path != "/"][:limit]
