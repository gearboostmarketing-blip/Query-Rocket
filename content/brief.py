"""Copy Rocket's content brief: look at the pages already ranking for the keyword and say what a post needs to compete.

The top Google results come from Serper.dev (Settings → Google Maps & search: Serper key), or from links the writer
pastes. Each page is read (safely: public addresses only, short timeouts), its main text is measured, and the words and
phrases most of them share become the term list the editor scores the draft against as you type."""
import logging
import re
import statistics
from collections import Counter
from urllib.parse import urlparse

import httpx
from celery import shared_task
from django.utils import timezone

from core import conf
from core.netguard import SafeTransport

from .models import Brief

log = logging.getLogger(__name__)
SERPER = "https://google.serper.dev/search"
TRANSPORT = None           # tests swap in httpx.MockTransport (pages)
SERP_TRANSPORT = None      # tests swap in httpx.MockTransport (Serper)
MAX_PAGES = 8
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
SKIP_HOSTS = re.compile(r"(^|\.)(youtube\.com|facebook\.com|instagram\.com|tiktok\.com|pinterest\.com|reddit\.com|quora\.com|"
                        r"amazon\.com|x\.com|twitter\.com|linkedin\.com|yelp\.com)$")

STOP = set("""a about above after again against all am an and any are aren't as at be because been before being below between
both but by can can't cannot could couldn't did didn't do does doesn't doing don't down during each few for from further had
hadn't has hasn't have haven't having he he'd he'll he's her here here's hers herself him himself his how how's i i'd i'll i'm
i've if in into is isn't it it's its itself let's me more most mustn't my myself no nor not of off on once only or other ought
our ours ourselves out over own same shan't she she'd she'll she's should shouldn't so some such than that that's the their
theirs them themselves then there there's these they they'd they'll they're they've this those through to too under until up
very was wasn't we we'd we'll we're we've were weren't what what's when when's where where's which while who who's whom why
why's with won't would wouldn't you you'd you'll you're you've your yours yourself yourselves also just will may might one two
get got like make many much new use used using way well even still really us via per etc can will need needs one's every
click here read more privacy policy cookie cookies menu home contact copyright rights reserved sign login log subscribe share
""".split())


class BriefError(Exception):
    pass


def configured():
    return bool(conf.get("SERP_API_KEY"))


def search(keyword, location=""):
    key = conf.get("SERP_API_KEY")
    if not key:
        raise BriefError("Add a Serper.dev key under Settings (Google Maps & search), or paste the top results' links.")
    body = {"q": keyword, "gl": "us", "hl": "en", "num": 10}
    if location:
        body["location"] = location
    with httpx.Client(timeout=20, transport=SERP_TRANSPORT) as h:
        r = h.post(SERPER, json=body, headers={"X-API-KEY": key, "Content-Type": "application/json"})
    if r.status_code in (401, 403):
        raise BriefError("Serper didn't accept the key. Check it under Settings.")
    if r.status_code >= 400:
        raise BriefError(f"The search didn't work ({r.status_code}). Try again in a minute.")
    d = r.json()
    organic = [{"pos": o.get("position") or i + 1, "url": o.get("link", ""), "title": o.get("title", "")}
               for i, o in enumerate(d.get("organic") or []) if o.get("link")]
    questions = [q.get("question", "") for q in d.get("peopleAlsoAsk") or [] if q.get("question")]
    related = [q.get("query", "") for q in d.get("relatedSearches") or [] if q.get("query")]
    return organic, questions, related


def main_text(html):
    """(title, headings [(level, text)], text) of the page's main content."""
    title = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    title = re.sub(r"\s+", " ", title.group(1)).strip() if title else ""
    html = re.sub(r"<!--.*?-->", " ", html, flags=re.S)
    html = re.sub(r"<(script|style|noscript|svg|form|iframe|template)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    for tag in ("article", "main"):
        m = re.search(rf"<{tag}[^>]*>(.*)</{tag}>", html, re.S | re.I)
        if m and len(m.group(1)) > 2000:
            html = m.group(1)
            break
    else:
        html = re.sub(r"<(nav|header|footer|aside)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    heads = [(int(lv), re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t)).strip())
             for lv, t in re.findall(r"<h([1-4])[^>]*>(.*?)</h\1>", html, re.S | re.I)]
    heads = [(lv, _unescape(t)[:160]) for lv, t in heads if t][:60]
    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", _unescape(text)).strip()
    return _unescape(title), heads, text


def _unescape(s):
    import html as h
    return h.unescape(s or "")


WORD = re.compile(r"[a-z][a-z'\-]{1,30}")


def tokens(text):
    return [w.strip("'-") for w in WORD.findall(text.lower())]


def grams(words):
    out = Counter()
    n = len(words)
    for i, w in enumerate(words):
        if w not in STOP and len(w) > 2:
            out[w] += 1
        if i + 1 < n:
            a, b = w, words[i + 1]
            if a not in STOP and b not in STOP:
                out[f"{a} {b}"] += 1
        if i + 2 < n:
            a, b, c = w, words[i + 1], words[i + 2]
            if a not in STOP and c not in STOP:
                out[f"{a} {b} {c}"] += 1
    return out


def term_list(texts, keyword, limit=40):
    """Words and phrases most top pages use, with how often a typical page uses them."""
    per_page = [grams(tokens(t)) for t in texts]
    n = len(per_page)
    if n == 0:
        return []
    df = Counter()
    for g in per_page:
        df.update(set(g))
    need = max(2, round(n * 0.4))
    kw = set(tokens(keyword))
    out = []
    for term, pages in df.items():
        if pages < need:
            continue
        counts = sorted(g[term] for g in per_page if g[term])
        med = statistics.median(counts)
        if med < 1:
            continue
        weight = pages / n * (1.6 if " " in term else 1.0) * (0.6 if set(term.split()) <= kw else 1.0)
        out.append({"term": term, "pages": pages, "low": max(1, int(counts[len(counts) // 4])), "high": max(1, int(round(med * 1.5))),
                    "_w": weight + min(med, 20) / 100})
    out.sort(key=lambda t: -t["_w"])
    # Drop single words already covered by a chosen phrase that's just as common.
    chosen = []
    for t in out:
        if " " not in t["term"] and any(t["term"] in c["term"].split() and c["pages"] >= t["pages"] for c in chosen):
            continue
        chosen.append(t)
        if len(chosen) >= limit:
            break
    for t in chosen:
        t.pop("_w", None)
    return chosen


def fetch(url):
    with httpx.Client(transport=TRANSPORT or SafeTransport(), timeout=15, follow_redirects=True, max_redirects=4,
                      headers={"User-Agent": UA, "Accept": "text/html", "Accept-Language": "en-US"}) as h:
        r = h.get(url)
    if r.status_code >= 400 or "html" not in r.headers.get("content-type", "text/html"):
        raise BriefError(f"{r.status_code}")
    return r.text[:1_500_000]


def build(brief, urls=None):
    """Fill the brief. `urls` (pasted by the writer) replaces the search."""
    brief.status, brief.error = Brief.RUNNING, ""
    brief.save(update_fields=["status", "error"])
    questions, related = [], []
    if urls:
        results = [{"pos": i + 1, "url": u, "title": ""} for i, u in enumerate(urls)]
    else:
        results, questions, related = search(brief.keyword, brief.location)
    own = (urlparse(brief.item.client.main.url).hostname or "").removeprefix("www.") if brief.item.client.main else ""
    picked = []
    for r in results:
        host = (urlparse(r["url"]).hostname or "").lower().removeprefix("www.")
        r["ours"] = bool(own and host == own)
        if SKIP_HOSTS.search(host) or not r["url"].startswith(("http://", "https://")):
            r["ok"], r["skip"] = False, "Not an article (video, social or shop)"
            continue
        picked.append(r)
    texts = []
    for r in picked[:MAX_PAGES]:
        try:
            title, heads, text = main_text(fetch(r["url"]))
        except Exception as exc:  # noqa: BLE001 - one bad page shouldn't sink the brief
            r["ok"], r["skip"] = False, "Couldn't read the page"
            log.info("brief fetch %s: %s", r["url"], exc)
            continue
        words = len(text.split())
        if words < 150:
            r["ok"], r["skip"] = False, "Too little text to learn from"
            continue
        r.update({"ok": True, "title": r["title"] or title, "words": words, "headings": heads})
        if not r["ours"]:
            texts.append(text)
    counts = sorted(r["words"] for r in results if r.get("ok") and not r.get("ours"))
    if counts:
        brief.words = {"low": counts[len(counts) // 4], "median": int(statistics.median(counts)), "high": counts[(3 * len(counts)) // 4]}
    brief.terms = term_list(texts, brief.keyword)
    q_heads = [t for r in results if r.get("ok") for lv, t in r.get("headings", []) if t.endswith("?")]
    seen, qs = set(), []
    for q in questions + q_heads:
        k = re.sub(r"\W+", " ", q.lower()).strip()
        if k and k not in seen:
            seen.add(k)
            qs.append(q)
    brief.questions, brief.related, brief.results = qs[:15], related[:10], results
    brief.status = Brief.READY if texts else Brief.FAILED
    brief.error = "" if texts else "None of the top pages could be read. Paste a few links instead."
    brief.made_at = timezone.now()
    brief.save()
    return brief


@shared_task
def build_task(brief_id, urls=None):
    brief = Brief.objects.select_related("item", "item__client").filter(id=brief_id).first()
    if not brief:
        return
    try:
        build(brief, urls)
    except BriefError as exc:
        brief.status, brief.error = Brief.FAILED, str(exc)[:300]
        brief.save(update_fields=["status", "error"])
    except Exception as exc:  # noqa: BLE001
        log.exception("brief %s", brief_id)
        brief.status, brief.error = Brief.FAILED, f"Something went wrong ({exc.__class__.__name__}). Try again."
        brief.save(update_fields=["status", "error"])


def as_json(brief):
    return {"status": brief.status, "error": brief.error, "keyword": brief.keyword, "words": brief.words, "terms": brief.terms,
            "questions": brief.questions, "related": brief.related,
            "results": [{k: r.get(k) for k in ("pos", "url", "title", "words", "headings", "ok", "skip", "ours")} for r in brief.results],
            "made": timezone.localtime(brief.made_at).strftime("%b %-d, %Y") if brief.made_at else ""}
