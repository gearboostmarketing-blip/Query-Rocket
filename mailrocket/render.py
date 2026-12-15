"""Design → MJML → email HTML that works in Outlook, Gmail and Apple Mail, plus the plain-text version.

An email is compiled once (MJML is slow) with its merge tags left in place, then personalised per person with a
fast, escaped string merge. The footer (business name, postal address, unsubscribe) is always added.
"""
import hashlib
import json
import re
from html import escape

from mjml import mjml_to_html

from . import doc as D

ACCENT = "#B4471F"
UNSUB = "{{unsubscribe_url}}"
MERGE = re.compile(r"\{\{\s*([a-z_]+)\s*(?:\|\s*([^}]*?))?\s*\}\}")
TAGS = [("first_name", "First name"), ("last_name", "Last name"), ("name", "Full name"), ("email", "Email address"),
        ("business", "Business name"), ("website", "Website")]
_cache = {}

# The legacy block list (kept so older code and tests keep working).
BLOCK_TYPES = [("heading", "Heading"), ("text", "Text"), ("button", "Button"), ("image", "Image"), ("columns", "Two columns"),
               ("divider", "Divider"), ("spacer", "Space")]
FIELDS = {"heading": ["text"], "text": ["text"], "button": ["label", "url"], "image": ["src", "alt", "url"],
          "columns": ["left", "right"], "divider": [], "spacer": []}
STARTER = [
    {"type": "heading", "text": "Hi {{first_name|there}},"},
    {"type": "text", "text": "Write your message here. Keep it short and about one thing."},
    {"type": "button", "label": "Book now", "url": "https://"},
]


def merge(text, ctx, html=False):
    """{{first_name|there}} → the person's first name, or "there". Unknown tags become their fallback (or nothing)."""
    def rep(m):
        key, default = m.group(1), (m.group(2) or "").strip()
        if key == "unsubscribe_url":
            return m.group(0)
        v = str(ctx.get(key) or "") or default
        return escape(v) if html else v
    return MERGE.sub(rep, text or "")


def _a(v):
    return escape(str(v), quote=True)


def _links(html, color):
    return re.sub(r"<a href=", f'<a style="color:{color};text-decoration:underline" href=', html)


def _block(b, st, col_px):
    t = b["type"]
    if t == "heading":
        size = 28 if b.get("level") == 1 else 21
        return (f'<mj-text align="{b["align"]}" font-size="{size}px" font-weight="700" line-height="1.25" '
                f'color="{b.get("color") or st["heading"]}">{_links(b["html"], st["link"]) or "&nbsp;"}</mj-text>')
    if t == "text":
        size = b.get("size") or st["size"]
        return (f'<mj-text align="{b["align"]}" font-size="{size}px" line-height="1.6" color="{b.get("color") or st["text"]}">'
                f'{_links(b["html"], st["link"])}</mj-text>') if b["html"] else ""
    if t == "button":
        if not b["url"]:
            return ""
        width = ' width="100%"' if b.get("full") else ""
        return (f'<mj-button href="{_a(b["url"])}" align="{b["align"]}" background-color="{b.get("color") or st["button"]}" '
                f'color="{b.get("text_color") or st["button_text"]}" border-radius="{st["radius"]}px" font-size="{st["size"]}px" '
                f'font-weight="600" inner-padding="12px 26px"{width}>{escape(b["label"] or "Learn more")}</mj-button>')
    if t == "image":
        if not b["src"]:
            return ""
        px = max(40, int((col_px - 0) * b["width"] / 100))
        href = f' href="{_a(b["url"])}"' if b["url"] else ""
        return (f'<mj-image src="{_a(b["src"])}" alt="{_a(b["alt"])}"{href} width="{px}px" align="{b["align"]}" '
                f'border-radius="{st["radius"]}px" />')
    if t == "divider":
        return f'<mj-divider border-color="{b["color"]}" border-width="{b["thickness"]}px" />'
    if t == "spacer":
        return f'<mj-spacer height="{b["height"]}px" />'
    if t == "social":
        if not b["links"]:
            return ""
        names = dict(D.NETWORKS)
        links = " &nbsp;·&nbsp; ".join(f'<a href="{_a(l["url"])}" style="color:{st["link"]};text-decoration:none;font-weight:600">'
                                      f'{names[l["net"]]}</a>' for l in b["links"])
        return f'<mj-text align="{b["align"]}" font-size="14px" line-height="1.6">{links}</mj-text>'
    if t == "video":
        vid = D.youtube_id(b["url"])
        if not vid:
            return ""
        return (f'<mj-image src="https://img.youtube.com/vi/{vid}/hqdefault.jpg" alt="{_a(b["alt"])}" href="{_a(b["url"])}" '
                f'align="{b["align"]}" border-radius="{st["radius"]}px" />'
                f'<mj-text align="{b["align"]}" font-size="14px" padding-top="0"><a href="{_a(b["url"])}" '
                f'style="color:{st["link"]};font-weight:600;text-decoration:none">▶ {escape(b["alt"])}</a></mj-text>')
    if t == "quote":
        if not b["html"]:
            return ""
        who = f'<br/><span style="font-style:normal;font-size:14px;color:#777777">— {escape(b["author"])}</span>' if b["author"] else ""
        return (f'<mj-text align="{b["align"]}" font-size="{st["size"] + 2}px" line-height="1.55" color="{st["text"]}">'
                f'<div style="border-left:3px solid {st["link"]};padding-left:14px;font-style:italic">{_links(b["html"], st["link"])}{who}</div></mj-text>')
    return ""


def footer_html(client_name, address, unsubscribe_url=UNSUB):
    return (f"{escape(client_name)}<br/>{escape(address or '')}<br/>"
            f"You're getting this because you signed up with {escape(client_name)}. "
            f'<a href="{_a(unsubscribe_url)}" style="color:#888888">Unsubscribe</a>')


def to_mjml(d, subject, preheader, client_name, address):
    st = d["style"]
    font = D.FONTS[st["font"]]
    inner = st["width"] - 32
    sections = []
    for r in d["rows"]:
        widths = D.LAYOUTS[r["layout"]]
        bodies = ["".join(_block(b, st, inner * w / 100) for b in c["blocks"]) for w, c in zip(widths, r["cols"])]
        if not any(bodies):
            continue
        cols = [f'<mj-column width="{w}%">{body}</mj-column>' for w, body in zip(widths, bodies)]
        cls = ' css-class="qr-hide-mobile"' if r.get("hide_mobile") else ""
        sections.append(f'<mj-section background-color="{r.get("bg") or st["body"]}" padding="{r["pad"]}px 16px"{cls}>{"".join(cols)}</mj-section>')
    pre = f"<mj-preview>{escape(preheader)}</mj-preview>" if preheader else ""
    return (f'<mjml><mj-head><mj-title>{escape(subject)}</mj-title>{pre}'
            f'<mj-attributes><mj-all font-family="{_a(font)}" /><mj-text padding="6px 16px" /><mj-image padding="8px 16px" />'
            f'<mj-button padding="10px 16px" /></mj-attributes>'
            '<mj-style inline="inline">p { margin: 0 0 12px 0; } ul, ol { margin: 0 0 12px 0; padding-left: 22px; } li { margin: 0 0 4px 0; }</mj-style>'
            '<mj-style>@media only screen and (max-width:480px) { .qr-hide-mobile { display: none !important; } }</mj-style>'
            f'</mj-head><mj-body background-color="{st["bg"]}" width="{st["width"]}px">'
            '<mj-section padding="20px 0 0"><mj-column></mj-column></mj-section>'
            + "".join(sections) +
            f'<mj-section padding="16px 16px 28px"><mj-column><mj-text font-size="12px" color="#888888" align="center" line-height="1.5">'
            f'{footer_html(client_name, address)}</mj-text></mj-column></mj-section></mj-body></mjml>')


def compile_design(design, client_name, address):
    """(subject, preheader, html, text) with merge tags still in place. Cached by content."""
    d = D.of(design)
    key = hashlib.sha256(json.dumps([d, design.subject, design.preheader, client_name, address], sort_keys=True).encode()).hexdigest()
    hit = _cache.get(key)
    if hit:
        return hit
    html = mjml_to_html(to_mjml(d, design.subject or "", design.preheader or "", client_name, address)).html
    text = D.plain_text(d) + f"\n\n--\n{client_name}\n{address or ''}\nUnsubscribe: {UNSUB}"
    out = (design.subject or "", design.preheader or "", html, text)
    if len(_cache) > 64:
        _cache.clear()
    _cache[key] = out
    return out


def personalize(compiled, ctx, unsubscribe_url):
    subject, _pre, html, text = compiled
    return (merge(subject, ctx), merge(html, ctx, html=True).replace(UNSUB, _a(unsubscribe_url)),
            merge(text, ctx).replace(UNSUB, unsubscribe_url))


def render(design, ctx, client_name, address, unsubscribe_url):
    """(subject, html, text) for one person."""
    return personalize(compile_design(design, client_name, address), ctx, unsubscribe_url)
