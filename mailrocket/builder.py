"""Behind the email builder: saving designs, previews, the before-you-send checks, templates, sections and brand."""
import re
from concurrent.futures import ThreadPoolExecutor

import httpx

from . import doc as D, render

SPAM_WORDS = ["free!!", "100% free", "act now", "buy now", "cash bonus", "click here", "congratulations", "dear friend", "guarantee",
              "limited time", "no obligation", "risk-free", "risk free", "winner", "you've been selected", "urgent", "$$$", "earn money",
              "double your", "once in a lifetime", "call now", "order now", "special promotion", "this isn't spam", "100% satisfied"]
GMAIL_CLIP = 102 * 1024


def editable(design):
    """A campaign's design can change until it starts sending; automation emails always can."""
    try:
        camp = design.campaign
    except Exception:
        camp = None
    return camp is None or camp.status in ("draft", "scheduled")


def client_of(design):
    try:
        return design.campaign.client
    except Exception:
        pass
    try:
        return design.step.automation.client
    except Exception:
        return None


def subject_checks(subject, preheader):
    out = []
    s = subject.strip()
    if not s:
        return [("bad", "Add a subject line.")]
    n = len(render.merge(s, {"first_name": "Mary"}))
    if n > 60:
        out.append(("warn", f"The subject is {n} characters. Phones show about 40 to 60; put the point first."))
    elif n < 15:
        out.append(("warn", "The subject is very short. Say what's inside."))
    else:
        out.append(("good", f"Subject length is good ({n} characters)."))
    letters = [c for c in s if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.5 and len(letters) > 8:
        out.append(("bad", "The subject is mostly capitals. That reads as shouting and trips spam filters."))
    if s.count("!") > 1:
        out.append(("warn", "More than one exclamation mark in the subject looks like spam."))
    low = s.lower()
    hits = [w for w in SPAM_WORDS if w in low]
    if hits:
        out.append(("warn", f"“{hits[0]}” is a phrase spam filters look for. Say it another way."))
    if sum(1 for c in s if ord(c) > 0x2600) > 2:
        out.append(("warn", "Lots of emoji in the subject. One is plenty."))
    if not preheader.strip():
        out.append(("warn", "Add preview text: it shows after the subject in the inbox. Otherwise mail apps show the first words of the email."))
    return out


def content_checks(d, html):
    out = []
    blocks = list(D.blocks(d))
    if not blocks:
        return [("bad", "The email is empty.")]
    imgs = [b for b in blocks if b["type"] == "image"]
    empty = [b for b in imgs if not b["src"]]
    if empty:
        out.append(("bad", f"{len(empty)} image block{'s have' if len(empty) > 1 else ' has'} no picture yet (left out when sent)."))
    no_alt = [b for b in imgs if b["src"] and not b["alt"].strip()]
    if no_alt:
        out.append(("warn", f"{len(no_alt)} image{'s have' if len(no_alt) > 1 else ' has'} no description. Many inboxes hide images at first; the description shows instead."))
    btn = [b for b in blocks if b["type"] == "button" and not b["url"]]
    if btn:
        out.append(("bad", f"{len(btn)} button{'s have' if len(btn) > 1 else ' has'} no link (left out when sent)."))
    for b in blocks:
        for url in re.findall(r'href="([^"]+)"', b.get("html", "")) + [b.get("url", "")]:
            if url in ("https://", "http://"):
                out.append(("bad", "A link is just “https://”. Finish or remove it."))
                break
            if re.search(r"//(localhost|127\.|192\.168\.|10\.)", url):
                out.append(("bad", f"A link points to a private address ({url[:60]}). Recipients can't open it."))
                break
    text = D.plain_text(d)
    words = len(re.findall(r"\w+", text))
    if imgs and words < 40:
        out.append(("warn", "Mostly pictures and few words. Image-heavy emails land in spam more often; add a few sentences."))
    tags = set(re.findall(r"\{\{\s*([a-z_]+)", " ".join(b.get("html", "") + b.get("label", "") + b.get("url", "") for b in blocks)))
    known = {k for k, _ in render.TAGS} | {"unsubscribe_url"}
    unknown = tags - known
    if unknown:
        out.append(("bad", f"Unknown personal detail {{{{{sorted(unknown)[0]}}}}}. It would come out blank."))
    if re.search(r"\{\{\s*first_name\s*\}\}", " ".join(b.get("html", "") for b in blocks)):
        out.append(("warn", "{{first_name}} has no fallback: people without a name on file get “Hi ,”. Use {{first_name|there}}."))
    size = len(html.encode())
    if size > GMAIL_CLIP:
        out.append(("bad", f"The email is {size // 1024} KB. Gmail cuts emails over 102 KB (and hides the unsubscribe link). Remove some sections."))
    elif size > 80 * 1024:
        out.append(("warn", f"The email is {size // 1024} KB, close to Gmail's 102 KB cut-off."))
    if not any(s == "bad" for s, _ in out):
        out.append(("good", "Content checks passed."))
    return out


def link_checks(d, transport=None):
    """Open every link (in parallel, briefly) and report the ones that don't work."""
    from core.netguard import SafeTransport
    urls = []
    for b in D.blocks(d):
        for u in re.findall(r'href="(https?://[^"]+)"', b.get("html", "")) + [b.get("url", ""), b.get("src", "")]:
            if u.startswith(("http://", "https://")) and "{{" not in u and u not in urls:
                urls.append(u)
    urls = urls[:30]
    if not urls:
        return []

    def check(u):
        try:
            with httpx.Client(timeout=8, follow_redirects=True, transport=transport or SafeTransport(),
                              headers={"User-Agent": "Mozilla/5.0 (link check)"}) as h:
                r = h.head(u)
                if r.status_code in (405, 403, 501):
                    r = h.get(u)
                return u, r.status_code
        except Exception as exc:
            return u, str(exc.__class__.__name__)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(check, urls))
    bad = [(u, s) for u, s in results if not (isinstance(s, int) and s < 400)]
    if not bad:
        return [("good", f"All {len(urls)} links work.")]
    return [("bad", f"Broken link: {u[:80]} ({s})") for u, s in bad[:8]]


def brand_dict(client):
    from .models import Brand
    b = Brand.objects.filter(client=client).first()
    main = client.main
    out = {"name": client.name, "website": main.url if main else ""}
    if b:
        out.update(logo=b.logo, style=D.clean_style(b.style) if b.style else None, social=b.social, review_url=b.review_url)
    if not out.get("review_url"):
        try:
            from localrocket.views import review_link
            out["review_url"] = review_link(client) or ""
        except Exception:
            pass
    return out
