"""An email's design: rows of 1 to 3 columns holding blocks, plus a global style. Everything that comes from the
editor passes through clean() so only known blocks, safe links, real colours and tidy HTML are ever stored or sent.

doc = {"v": 2, "style": {...}, "rows": [{"id", "layout", "bg", "pad", "hide_mobile", "cols": [{"blocks": [...]}]}]}
"""
import re
import uuid
from html import escape

import nh3

LAYOUTS = {"1": [100], "1-1": [50, 50], "1-2": [33.33, 66.67], "2-1": [66.67, 33.33], "1-1-1": [33.33, 33.33, 33.34]}
BLOCKS = ("heading", "text", "button", "image", "divider", "spacer", "social", "video", "quote")
NETWORKS = [("facebook", "Facebook"), ("instagram", "Instagram"), ("linkedin", "LinkedIn"), ("youtube", "YouTube"),
            ("tiktok", "TikTok"), ("x", "X"), ("google", "Google reviews"), ("website", "Website")]
FONTS = {
    "helvetica": "Helvetica, Arial, sans-serif",
    "georgia": "Georgia, 'Times New Roman', serif",
    "verdana": "Verdana, Geneva, sans-serif",
    "trebuchet": "'Trebuchet MS', Helvetica, sans-serif",
    "system": "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif",
}
DEFAULT_STYLE = {"bg": "#f4f4f2", "body": "#ffffff", "width": 600, "font": "helvetica", "text": "#333333", "heading": "#1a1a1a",
                 "link": "#B4471F", "button": "#B4471F", "button_text": "#ffffff", "radius": 6, "size": 16}
MAX_ROWS, MAX_BLOCKS = 60, 200
COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
INLINE_TAGS = {"strong", "b", "em", "i", "u", "s", "a", "br", "span"}
TEXT_TAGS = INLINE_TAGS | {"p", "ul", "ol", "li"}


def new_id():
    return uuid.uuid4().hex[:10]


def _color(v, default):
    return v if isinstance(v, str) and COLOR.match(v) else default


def _num(v, lo, hi, default):
    try:
        return max(lo, min(hi, int(float(v))))
    except (TypeError, ValueError):
        return default


def safe_url(u, allow_merge=True):
    u = str(u or "").strip()[:2000]
    if allow_merge and re.fullmatch(r"\{\{\s*[a-z_]+\s*\}\}", u):
        return u
    return u if re.match(r"^(https?://[^\s<>\"]+|mailto:[^\s<>\"]+|tel:[+\d\s().-]+)$", u) else ""


def _link_filter(tag, attr, value):
    if tag == "a" and attr == "href":
        return safe_url(value) or None
    if tag == "span" and attr == "style":
        m = re.fullmatch(r"\s*color:\s*(#[0-9a-fA-F]{6});?\s*", value or "")
        return f"color: {m.group(1)}" if m else None
    return value


def clean_html(html, inline_only=False):
    return nh3.clean(str(html or "")[:20000], tags=INLINE_TAGS if inline_only else TEXT_TAGS,
                     attributes={"a": {"href"}, "span": {"style"}}, attribute_filter=_link_filter,
                     url_schemes={"http", "https", "mailto", "tel"}, link_rel=None, strip_comments=True).strip()


def youtube_id(url):
    m = re.search(r"(?:youtu\.be/|youtube(?:-nocookie)?\.com/(?:watch\?(?:.*&)?v=|embed/|shorts/|live/))([\w-]{11})", str(url or ""))
    return m.group(1) if m else ""


def clean_block(b):
    if not isinstance(b, dict) or b.get("type") not in BLOCKS:
        return None
    t = b["type"]
    out = {"id": str(b.get("id") or new_id())[:16], "type": t}
    align = b.get("align") if b.get("align") in ("left", "center", "right") else None
    if t == "heading":
        out.update(html=clean_html(b.get("html"), inline_only=True), level=1 if b.get("level") == 1 else 2, align=align or "left",
                   color=_color(b.get("color"), ""))
    elif t == "text":
        size = _num(b.get("size"), 0, 22, 0)  # 0 means "the email's text size"
        out.update(html=clean_html(b.get("html")), align=align or "left", color=_color(b.get("color"), ""), size=size if size >= 12 else 0)
    elif t == "button":
        out.update(label=str(b.get("label") or "")[:80], url=safe_url(b.get("url")), align=align or "center", full=bool(b.get("full")),
                   color=_color(b.get("color"), ""), text_color=_color(b.get("text_color"), ""))
    elif t == "image":
        out.update(src=safe_url(b.get("src"), allow_merge=False), alt=str(b.get("alt") or "")[:300], url=safe_url(b.get("url")),
                   width=_num(b.get("width"), 10, 100, 100), align=align or "center", wp_id=_num(b.get("wp_id"), 0, 10**12, 0))
    elif t == "divider":
        out.update(color=_color(b.get("color"), "#e6e6e6"), thickness=_num(b.get("thickness"), 1, 6, 1))
    elif t == "spacer":
        out.update(height=_num(b.get("height"), 4, 120, 24))
    elif t == "social":
        nets = dict(NETWORKS)
        links = [{"net": l.get("net"), "url": safe_url(l.get("url"), allow_merge=False)} for l in (b.get("links") or [])[:10]
                 if isinstance(l, dict) and l.get("net") in nets]
        out.update(links=[l for l in links if l["url"]], align=align or "center")
    elif t == "video":
        url = safe_url(b.get("url"), allow_merge=False)
        out.update(url=url, alt=str(b.get("alt") or "Watch the video")[:200], align=align or "center")
    elif t == "quote":
        out.update(html=clean_html(b.get("html"), inline_only=True), author=str(b.get("author") or "")[:120], align=align or "left")
    return out


def clean_style(s):
    s = s if isinstance(s, dict) else {}
    d = DEFAULT_STYLE
    return {"bg": _color(s.get("bg"), d["bg"]), "body": _color(s.get("body"), d["body"]), "width": _num(s.get("width"), 480, 700, d["width"]),
            "font": s.get("font") if s.get("font") in FONTS else d["font"], "text": _color(s.get("text"), d["text"]),
            "heading": _color(s.get("heading"), d["heading"]), "link": _color(s.get("link"), d["link"]),
            "button": _color(s.get("button"), d["button"]), "button_text": _color(s.get("button_text"), d["button_text"]),
            "radius": _num(s.get("radius"), 0, 30, d["radius"]), "size": _num(s.get("size"), 13, 20, d["size"])}


def clean_row(r):
    if not isinstance(r, dict):
        return None
    layout = r.get("layout") if r.get("layout") in LAYOUTS else "1"
    n = len(LAYOUTS[layout])
    cols_in = r.get("cols") if isinstance(r.get("cols"), list) else []
    cols = []
    for i in range(n):
        c = cols_in[i] if i < len(cols_in) and isinstance(cols_in[i], dict) else {}
        cols.append({"blocks": [x for x in (clean_block(b) for b in (c.get("blocks") or [])[:40]) if x]})
    # blocks from columns that no longer exist move into the last column rather than vanish
    for extra in cols_in[n:]:
        if isinstance(extra, dict):
            cols[-1]["blocks"] += [x for x in (clean_block(b) for b in (extra.get("blocks") or [])[:40]) if x]
    return {"id": str(r.get("id") or new_id())[:16], "layout": layout, "bg": _color(r.get("bg"), ""),
            "pad": _num(r.get("pad"), 0, 64, 12), "hide_mobile": bool(r.get("hide_mobile")), "cols": cols}


def clean(doc):
    doc = doc if isinstance(doc, dict) else {}
    rows = [x for x in (clean_row(r) for r in (doc.get("rows") or [])[:MAX_ROWS]) if x]
    n = 0
    for r in rows:
        for c in r["cols"]:
            room = max(0, MAX_BLOCKS - n)
            c["blocks"] = c["blocks"][:room]
            n += len(c["blocks"])
    return {"v": 2, "style": clean_style(doc.get("style")), "rows": rows}


def blocks(doc):
    for r in doc.get("rows", []):
        for c in r["cols"]:
            yield from c["blocks"]


# ------------------------------------------------------------------ older designs (a flat list of blocks)

def _md_inline(text):
    t = escape(text or "", quote=False)
    t = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", r'<a href="\2">\1</a>', t)
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"(?<![*\w])\*(?!\*)(.+?)\*(?!\w)", r"<em>\1</em>", t)
    return t


def _md_text(text):
    return "".join(f"<p>{'<br>'.join(_md_inline(l) for l in para.splitlines())}</p>" for para in re.split(r"\n\s*\n", text or "") if para.strip())


def from_legacy(blocks_list):
    rows = []
    for b in blocks_list or []:
        t = b.get("type")
        if t == "heading":
            blk = {"type": "heading", "html": _md_inline(b.get("text")), "level": 2}
        elif t == "text":
            blk = {"type": "text", "html": _md_text(b.get("text"))}
        elif t == "button":
            blk = {"type": "button", "label": b.get("label"), "url": b.get("url")}
        elif t == "image":
            blk = {"type": "image", "src": b.get("src"), "alt": b.get("alt"), "url": b.get("url")}
        elif t in ("divider", "spacer"):
            blk = {"type": t}
        elif t == "columns":
            rows.append({"layout": "1-1", "cols": [{"blocks": [{"type": "text", "html": _md_text(b.get("left"))}]},
                                                    {"blocks": [{"type": "text", "html": _md_text(b.get("right"))}]}]})
            continue
        else:
            continue
        rows.append({"layout": "1", "cols": [{"blocks": [blk]}]})
    return clean({"rows": rows})


def of(design):
    """The design's document, converting older designs on the fly."""
    if design.doc and design.doc.get("v") == 2:
        return design.doc
    return from_legacy(design.blocks)


def plain_text(doc):
    """What a text-only mail app shows. Links are written out after their words."""
    out = []
    for b in blocks(doc):
        t = b["type"]
        if t in ("heading", "text", "quote"):
            h = re.sub(r'<a href="([^"]+)">(.*?)</a>', r"\2 (\1)", b.get("html", ""))
            h = re.sub(r"</(p|li)>", "\n", h)
            h = re.sub(r"<li>", "- ", h)
            h = re.sub(r"<br\s*/?>", "\n", h)
            txt = re.sub(r"<[^>]+>", "", h)
            from html import unescape
            txt = unescape(txt).strip()
            if t == "quote" and b.get("author"):
                txt += f"\n— {b['author']}"
            if txt:
                out.append(txt)
        elif t == "button" and b.get("url"):
            out.append(f"{b.get('label') or 'Learn more'}: {b['url']}")
        elif t == "video" and b.get("url"):
            out.append(f"{b.get('alt') or 'Watch the video'}: {b['url']}")
        elif t == "social" and b.get("links"):
            names = dict(NETWORKS)
            out.append("\n".join(f"{names[l['net']]}: {l['url']}" for l in b["links"]))
    return "\n\n".join(out)


# ------------------------------------------------------------------ starting points

def _row(*blocks_, layout="1", **kw):
    if layout == "1":
        cols = [{"blocks": list(blocks_)}]
    else:
        cols = [{"blocks": [b] if not isinstance(b, list) else b} for b in blocks_]
    return {"layout": layout, "cols": cols, **kw}


def _logo(brand):
    if brand and brand.get("logo"):
        return _row({"type": "image", "src": brand["logo"], "alt": brand.get("name", ""), "width": 40, "url": brand.get("website", "")}, pad=20)
    return _row({"type": "heading", "html": escape(brand.get("name", "") if brand else ""), "level": 2, "align": "center"}, pad=20)


def _social(brand):
    links = (brand or {}).get("social") or []
    return [_row({"type": "social", "links": links})] if links else []


STARTERS = [
    ("blank", "Blank", "Start from nothing."),
    ("newsletter", "Newsletter", "A short update with a main story and two smaller ones."),
    ("promo", "Offer or announcement", "One message, one button."),
    ("welcome", "Welcome", "For new subscribers: who you are and what to expect."),
    ("review", "Review request", "Thank a customer and ask for a Google review."),
    ("reminder", "Seasonal reminder", "Time for a service, with a booking button."),
]


def starter(key, brand=None):
    b = brand or {}
    style = clean_style(b.get("style") or {})
    book = b.get("website") or "https://"
    if key == "newsletter":
        rows = [_logo(b),
                _row({"type": "image", "src": "", "alt": "", "width": 100}),
                _row({"type": "heading", "html": "Hi {{first_name|there}}, here's what's new", "level": 1},
                     {"type": "text", "html": "<p>Lead with the most useful thing you have to say this month. Keep it to a few sentences.</p>"},
                     {"type": "button", "label": "Read more", "url": book}),
                _row({"type": "divider"}),
                _row([{"type": "image", "src": "", "alt": ""}, {"type": "heading", "html": "Second story", "level": 2},
                      {"type": "text", "html": "<p>A line or two, then a link.</p>"}],
                     [{"type": "image", "src": "", "alt": ""}, {"type": "heading", "html": "Third story", "level": 2},
                      {"type": "text", "html": "<p>A line or two, then a link.</p>"}], layout="1-1"),
                *_social(b)]
    elif key == "promo":
        rows = [_logo(b), _row({"type": "image", "src": "", "alt": ""}),
                _row({"type": "heading", "html": "The offer, in plain words", "level": 1, "align": "center"},
                     {"type": "text", "html": "<p>Who it's for, what they get, and until when.</p>", "align": "center"},
                     {"type": "button", "label": "Book now", "url": book}), *_social(b)]
    elif key == "welcome":
        rows = [_logo(b),
                _row({"type": "heading", "html": "Welcome, {{first_name|friend}}!", "level": 1},
                     {"type": "text", "html": "<p>Thanks for signing up. Here's who we are, what we'll send you (and how often), and something useful to start.</p>"},
                     {"type": "button", "label": "Get your guide", "url": book}), *_social(b)]
    elif key == "review":
        rows = [_logo(b),
                _row({"type": "heading", "html": "Thank you, {{first_name|there}}", "level": 1},
                     {"type": "text", "html": "<p>Thanks for choosing us. If you have a minute, a quick Google review helps other people find a business they can trust.</p>"},
                     {"type": "button", "label": "Leave a review", "url": b.get("review_url") or "https://"},
                     {"type": "text", "html": "<p>Something not right? Just reply to this email and we'll make it right.</p>"})]
    elif key == "reminder":
        rows = [_logo(b),
                _row({"type": "heading", "html": "Time for your next visit", "level": 1},
                     {"type": "text", "html": "<p>Hi {{first_name|there}}, it's about time for a check-up. Book a time that suits you.</p>"},
                     {"type": "button", "label": "Book a time", "url": book}), *_social(b)]
    else:
        rows = [_row({"type": "text", "html": "<p>Hi {{first_name|there}},</p><p>Start writing here.</p>"})]
    return clean({"style": style, "rows": rows})
