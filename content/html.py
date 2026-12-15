"""The editor's HTML: cleaned on the way in, adapted for WordPress and PDFs on the way out."""
import re
from html import escape, unescape
from html.parser import HTMLParser

import nh3

RICH_KINDS = ("blog", "page", "magnet", "video", "email", "other")

TAGS = {"p", "h2", "h3", "h4", "strong", "b", "em", "i", "u", "s", "mark", "code", "pre", "a", "ul", "ol", "li", "blockquote",
        "hr", "br", "img", "figure", "figcaption", "table", "thead", "tbody", "tr", "th", "td", "div", "iframe", "label", "input"}
ATTRS = {
    "*": {"style"},
    "a": {"href", "target", "rel"},
    "img": {"src", "alt", "width", "height", "loading", "class", "data-wp-id"},
    "figure": {"class"},
    "ul": {"data-type"},
    "li": {"data-type", "data-checked"},
    "div": {"data-youtube-video", "class"},
    "iframe": {"src", "width", "height", "allowfullscreen", "frameborder", "allow"},
    "th": {"colspan", "rowspan"},
    "td": {"colspan", "rowspan"},
    "input": {"type", "checked", "disabled"},
    "label": set(),
}
YOUTUBE = re.compile(r"^https://(www\.)?(youtube-nocookie\.com|youtube\.com)/embed/[\w-]{6,20}(\?[\w=&%-]*)?$")


def _filter(tag, attr, value):
    if attr == "style":
        m = re.fullmatch(r"\s*text-align:\s*(left|center|right|justify);?\s*", value or "")
        return f"text-align: {m.group(1)}" if m else None
    if tag == "iframe" and attr == "src":
        return value if YOUTUBE.match(value or "") else None
    if tag == "input" and attr == "type":
        return value if value == "checkbox" else None
    if tag == "img" and attr == "class":
        return value if re.fullmatch(r"wp-image-\d+", value or "") else None
    if tag in ("div", "figure") and attr == "class":
        return value if value in ("qr-video", "qr-figure") else None
    return value


def sanitize(html):
    """Only the formatting the editor makes. Scripts, event handlers, unknown embeds and styles are removed."""
    return nh3.clean(html or "", tags=TAGS, attributes=ATTRS, attribute_filter=_filter, url_schemes={"http", "https", "mailto", "tel"},
                     link_rel=None, strip_comments=True).strip()


def text_of(html):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html or ""))).strip()


def words(html):
    return len(re.findall(r"[\w'’-]+", text_of(html)))


def for_wordpress(html):
    """WordPress strips iframes and checkboxes from drafts: a YouTube link on its own line embeds itself, and
    checklists become ☐ lines."""
    def video(m):
        vid = re.search(r"/embed/([\w-]{6,20})", m.group(0))
        return f"\n<p>https://www.youtube.com/watch?v={vid.group(1)}</p>\n" if vid else ""
    html = re.sub(r'<div[^>]*data-youtube-video[^>]*>.*?</div>', video, html or "", flags=re.S)
    html = re.sub(r'<ul data-type="taskList">', '<ul class="qr-checklist" style="list-style:none;padding-left:0">', html)
    html = re.sub(r'<li data-type="taskItem" data-checked="(true|false)">\s*(?:<label>.*?</label>)?\s*(?:<div>)?',
                  lambda m: "<li>" + ("☑ " if m.group(1) == "true" else "☐ "), html, flags=re.S)
    html = re.sub(r"(<li>[☐☑] )<p>(.*?)</p>(?:</div>)?", r"\1\2", html, flags=re.S)
    return html


class _ToMd(HTMLParser):
    """HTML → the Markdown the PDF builder reads (headings, paragraphs, lists, checklists, bold, italic)."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.buf, self.lists, self.task = [], [], [], None

    def _flush(self, prefix=""):
        text = re.sub(r"\s+", " ", "".join(self.buf)).strip()
        self.buf = []
        if text:
            self.out.append(prefix + text)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("p", "h2", "h3", "h4", "blockquote", "figcaption") and not self.lists:
            self._flush()
        if tag in ("ul", "ol"):
            self._flush()
            self.lists.append(tag)
        elif tag == "li":
            self._flush()
            self.task = a.get("data-checked") if a.get("data-type") == "taskItem" else None
        elif tag in ("strong", "b"):
            self.buf.append("**")
        elif tag in ("em", "i"):
            self.buf.append("*")
        elif tag == "br":
            self.buf.append(" ")

    def handle_endtag(self, tag):
        if tag in ("strong", "b"):
            self.buf.append("**")
        elif tag in ("em", "i"):
            self.buf.append("*")
        elif tag in ("h2", "h3", "h4"):
            self._flush("#" * (int(tag[1]) - 1) + " ")
            self.out.append("")
        elif tag == "li":
            kind = self.lists[-1] if self.lists else "ul"
            self._flush("- [ ] " if self.task is not None else ("1. " if kind == "ol" else "- "))
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self.out.append("")
        elif tag in ("p", "blockquote") and not self.lists:
            self._flush()
            self.out.append("")

    def handle_data(self, data):
        self.buf.append(data)


def to_markdown(html):
    p = _ToMd()
    p.feed(html or "")
    p._flush()
    return re.sub(r"\n{3,}", "\n\n", "\n".join(p.out)).strip()


def from_markdown(md_text):
    """Older Markdown items opened in the editor (and AI drafts, which come as Markdown)."""
    from . import md
    return md.to_html(md_text, tasks=True)
