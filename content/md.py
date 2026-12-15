"""A small, safe Markdown to HTML converter for drafts sent to WordPress (headings, lists, bold, italic, links)."""
import re
from html import escape


def _inline(t):
    t = escape(t, quote=False)
    t = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", lambda m: f'<a href="{escape(m.group(2))}">{m.group(1)}</a>', t)
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
    return re.sub(r"(?<![*\w])\*(?!\*)(.+?)\*(?!\w)", r"<em>\1</em>", t)


def to_html(md, tasks=False):
    """tasks=True keeps '- [ ]' lines as editor checklists instead of plain bullets."""
    out, para, items, kind = [], [], [], None

    def flush():
        nonlocal kind
        if para:
            out.append("<p>" + _inline(" ".join(para)) + "</p>")
            para.clear()
        if items and kind == "task":
            out.append('<ul data-type="taskList">' + "".join(f'<li data-type="taskItem" data-checked="false"><p>{_inline(i)}</p></li>' for i in items) + "</ul>")
            items.clear()
            kind = None
        elif items:
            out.append(f"<{kind}>" + "".join(f"<li>{_inline(i)}</li>" for i in items) + f"</{kind}>")
            items.clear()
            kind = None

    for line in (md or "").splitlines():
        s = line.strip()
        if not s:
            flush()
            continue
        h = re.match(r"^(#{1,4})\s+(.*)", s)
        if h:
            flush()
            level = max(2, min(4, len(h.group(1))))  # the post title is the h1, so # and ## are both sections
            out.append(f"<h{level}>{_inline(h.group(2))}</h{level}>")
        elif tasks and re.match(r"^- \[ ?\]\s+", s):
            if para or kind != "task":
                flush()
            kind = "task"
            items.append(re.sub(r"^- \[ ?\]\s+", "", s))
        elif re.match(r"^([-*•]|- \[ ?\])\s+", s):
            if para or kind in ("ol", "task"):
                flush()
            kind = "ul"
            items.append(re.sub(r"^(- \[ ?\]|[-*•])\s+", "", s))
        elif re.match(r"^\d+[.)]\s+", s):
            if para or kind in ("ul", "task"):
                flush()
            kind = "ol"
            items.append(re.sub(r"^\d+[.)]\s+", "", s))
        else:
            if items:
                flush()
            para.append(s)
    flush()
    return "\n".join(out)
