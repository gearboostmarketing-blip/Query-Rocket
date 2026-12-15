"""Blocks → MJML → email HTML that works in Outlook, Gmail and Apple Mail. Plus the plain-text version.

A block is a dict: {"type": "heading"|"text"|"button"|"image"|"divider"|"spacer"|"columns", ...fields}.
The footer (business name, postal address, unsubscribe) is always added and can't be removed.
"""
import re
from html import escape

from mjml import mjml_to_html

BLOCK_TYPES = [("heading", "Heading"), ("text", "Text"), ("button", "Button"), ("image", "Image"), ("columns", "Two columns"),
               ("divider", "Divider"), ("spacer", "Space")]
FIELDS = {"heading": ["text"], "text": ["text"], "button": ["label", "url"], "image": ["src", "alt", "url"],
          "columns": ["left", "right"], "divider": [], "spacer": []}
ACCENT = "#B4471F"


def _safe_url(u):
    u = (u or "").strip()
    return u if re.match(r"^(https?://|mailto:|tel:|\{\{)", u) else ""


def _rich(text, ctx):
    """Plain text with **bold**, *italic*, [links](https://...) and {{first_name}}. Escaped first."""
    t = escape(merge(text or "", ctx), quote=False)
    t = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", lambda m: f'<a href="{escape(m.group(2))}" style="color:{ACCENT}">{m.group(1)}</a>', t)
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"(?<![*\w])\*(?!\*)(.+?)\*(?!\w)", r"<em>\1</em>", t)
    return "<br/>".join(t.splitlines())


def merge(text, ctx):
    def rep(m):
        key, _, default = m.group(1).partition("|")
        return str(ctx.get(key.strip(), "") or default.strip())
    return re.sub(r"\{\{\s*([a-z_]+(?:\s*\|\s*[^}]*)?)\s*\}\}", rep, text or "")


def to_mjml(design, ctx, footer):
    accent = ctx.get("accent") or ACCENT
    parts = []
    for b in design.blocks or []:
        t = b.get("type")
        if t == "heading":
            parts.append(f'<mj-text font-size="24px" font-weight="700" color="#1a1a1a" line-height="1.25">{_rich(b.get("text"), ctx)}</mj-text>')
        elif t == "text":
            parts.append(f'<mj-text font-size="16px" line-height="1.6" color="#333333">{_rich(b.get("text"), ctx)}</mj-text>')
        elif t == "button" and _safe_url(b.get("url")):
            parts.append(f'<mj-button background-color="{accent}" color="#ffffff" border-radius="6px" font-size="16px" href="{escape(merge(_safe_url(b.get("url")), ctx))}">{escape(merge(b.get("label") or "Learn more", ctx))}</mj-button>')
        elif t == "image" and _safe_url(b.get("src")):
            link = f' href="{escape(_safe_url(b.get("url")))}"' if _safe_url(b.get("url")) else ""
            parts.append(f'<mj-image src="{escape(_safe_url(b.get("src")))}" alt="{escape(b.get("alt") or "")}"{link} border-radius="6px" />')
        elif t == "divider":
            parts.append('<mj-divider border-color="#e6e6e6" border-width="1px" />')
        elif t == "spacer":
            parts.append('<mj-spacer height="16px" />')
        elif t == "columns":
            parts.append(None)
            parts.append(("cols", _rich(b.get("left"), ctx), _rich(b.get("right"), ctx)))
    body, column = [], []

    def close():
        if column:
            body.append('<mj-section padding="0 24px"><mj-column>' + "".join(column) + "</mj-column></mj-section>")
            column.clear()

    for p in parts:
        if p is None:
            close()
        elif isinstance(p, tuple):
            body.append(f'<mj-section padding="0 24px"><mj-column><mj-text font-size="15px" line-height="1.6">{p[1]}</mj-text></mj-column>'
                        f'<mj-column><mj-text font-size="15px" line-height="1.6">{p[2]}</mj-text></mj-column></mj-section>')
        else:
            column.append(p)
    close()
    pre = f'<mj-preview>{escape(merge(design.preheader, ctx))}</mj-preview>' if design.preheader else ""
    return (f'<mjml><mj-head><mj-title>{escape(merge(design.subject, ctx))}</mj-title>{pre}'
            '<mj-attributes><mj-all font-family="Helvetica, Arial, sans-serif" /></mj-attributes></mj-head>'
            '<mj-body background-color="#f4f4f2"><mj-section padding="24px 0 0"><mj-column></mj-column></mj-section>'
            '<mj-wrapper background-color="#ffffff" padding="16px 0" border-radius="8px">' + "".join(body) + '</mj-wrapper>'
            f'<mj-section><mj-column><mj-text font-size="12px" color="#888888" align="center" line-height="1.5">{footer}</mj-text>'
            '</mj-column></mj-section></mj-body></mjml>')


def footer_html(client_name, address, unsubscribe_url):
    return (f"{escape(client_name)}<br/>{escape(address or '')}<br/>"
            f'You\'re getting this because you signed up with {escape(client_name)}. '
            f'<a href="{escape(unsubscribe_url)}" style="color:#888888">Unsubscribe</a>')


def render(design, ctx, client_name, address, unsubscribe_url):
    """(subject, html, text) for one person."""
    footer = footer_html(client_name, address, unsubscribe_url)
    html = mjml_to_html(to_mjml(design, ctx, footer)).html
    text_parts = []
    for b in design.blocks or []:
        t = b.get("type")
        if t in ("heading", "text"):
            text_parts.append(re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", merge(b.get("text", ""), ctx)).replace("**", ""))
        elif t == "button" and _safe_url(b.get("url")):
            text_parts.append(f"{merge(b.get('label') or 'Learn more', ctx)}: {merge(b.get('url'), ctx)}")
        elif t == "columns":
            text_parts += [merge(b.get("left", ""), ctx), merge(b.get("right", ""), ctx)]
    text_parts.append(f"--\n{client_name}\n{address or ''}\nUnsubscribe: {unsubscribe_url}")
    return merge(design.subject, ctx), html, "\n\n".join(p for p in text_parts if p.strip())


STARTER = [
    {"type": "heading", "text": "Hi {{first_name|there}},"},
    {"type": "text", "text": "Write your message here. Keep it short and about one thing."},
    {"type": "button", "label": "Book now", "url": "https://"},
]
