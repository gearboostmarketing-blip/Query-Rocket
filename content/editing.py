"""Saving writing safely: clean HTML, a version history, and no silent overwrites when two people edit at once."""
import json
from datetime import timedelta

from django.utils import timezone
from django.utils.text import slugify

from . import html as h
from .models import Item, Revision

KEEP_REVISIONS = 100
AUTOSAVE_EVERY = timedelta(minutes=10)


def is_rich(item):
    return item.kind in h.RICH_KINDS


def body_html(item):
    """The item's text as editor HTML, converting older Markdown items."""
    if not item.body:
        return ""
    return item.body if item.body_format == "html" else h.from_markdown(item.body)


def body_markdown(item):
    return h.to_markdown(item.body) if item.body_format == "html" else (item.body or "")


def version(item):
    return item.updated_at.isoformat() if item.updated_at else ""


def stale(item, posted_version, user):
    """True when someone else saved after this person loaded the page."""
    if not posted_version or not item.updated_at:
        return False
    return item.updated_at.isoformat() != posted_version and item.updated_by != user.get_username()


def snapshot(item, note, user, title=None, body=None, merge_autosave=False):
    """Record a version. Autosaves by the same person within 10 minutes update one row instead of piling up."""
    title = item.title if title is None else title
    body = item.body if body is None else body
    if not body.strip() and not title.strip():
        return None
    last = item.revisions.first()
    if last and last.body == body and last.title == title:
        return last
    by = user.get_username() if user else ""
    if merge_autosave and last and last.note == "Autosave" and last.by == by and last.at > timezone.now() - AUTOSAVE_EVERY:
        last.title, last.body, last.words = title, body, h.words(body)
        last.save(update_fields=["title", "body", "words"])
        return last
    rev = Revision.objects.create(item=item, title=title[:300], body=body, body_format=item.body_format if body is item.body else "html",
                                  words=h.words(body), note=note[:120], by=by)
    old = list(item.revisions.values_list("id", flat=True)[KEEP_REVISIONS:])
    if old:
        Revision.objects.filter(id__in=old).delete()
    return rev


def _list(raw):
    if isinstance(raw, list):
        vals = raw
    else:
        vals = str(raw or "").replace(";", ",").split(",")
    out = []
    for v in vals:
        v = " ".join(str(v).split())[:60]
        if v and v.lower() not in {x.lower() for x in out}:
            out.append(v)
    return out[:20]


def apply_fields(item, data):
    """Set the writing fields from a form or autosave post (a dict-like). Returns True if the text changed."""
    before = (item.title, item.body)
    if "title" in data:
        item.title = str(data.get("title", "")).strip()[:300]
    if "body" in data and is_rich(item):
        item.body = h.sanitize(str(data.get("body", "")))
        item.body_format = "html"
    elif "body" in data:
        item.body = str(data.get("body", ""))
    if "slug" in data:
        item.slug = slugify(str(data.get("slug", "")))[:120]
    for f, n in (("excerpt", 1000), ("meta_title", 120), ("meta_description", 320), ("focus_keyword", 100)):
        if f in data:
            setattr(item, f, " ".join(str(data.get(f, "")).split())[:n] if f != "excerpt" else str(data.get(f, "")).strip()[:n])
    for f in ("categories", "tags"):
        if f in data:
            setattr(item, f, _list(data.get(f)))
    if "featured" in data:
        try:
            fe = json.loads(data.get("featured") or "{}") if isinstance(data.get("featured"), str) else (data.get("featured") or {})
            item.featured = {"id": int(fe["id"]), "url": str(fe.get("url", ""))[:1000], "alt": str(fe.get("alt", ""))[:300]} if fe.get("id") else {}
        except (ValueError, KeyError, TypeError):
            pass
    return (item.title, item.body) != before


def wordpress_payload(item):
    html = h.for_wordpress(item.body) if item.body_format == "html" else __import__("content.md", fromlist=["to_html"]).to_html(item.body)
    p = {"title": item.title or "Draft", "html": html, "type": "page" if item.kind == Item.PAGE else "post", "post_id": item.wp_post_id or 0}
    if item.slug:
        p["slug"] = item.slug
    if item.excerpt:
        p["excerpt"] = item.excerpt
    if item.kind == Item.BLOG:
        p["categories"], p["tags"] = item.categories, item.tags
    if item.featured.get("id"):
        p["featured_id"] = item.featured["id"]
    for f in ("meta_title", "meta_description", "focus_keyword"):
        if getattr(item, f):
            p[f] = getattr(item, f)
    return p


REWRITE = {
    "clearer": "Rewrite this so it's clearer and easier to follow. Keep the meaning and every fact.",
    "shorter": "Make this shorter: cut filler and repetition, keep every fact and the meaning.",
    "longer": "Expand this with useful, specific detail a customer would want. Don't invent facts, prices or claims; where a specific is needed and unknown write [ADD: what's needed].",
    "grammar": "Fix spelling, grammar and punctuation only. Change nothing else.",
    "friendlier": "Make this warmer and friendlier, like a helpful local business owner talking. Keep every fact.",
    "professional": "Make this more polished and professional, still plain and warm. Keep every fact.",
    "simpler": "Use simpler, everyday words and shorter sentences, for a reading age of about 12. Keep every fact.",
}
REWRITE_TOOL = {"name": "rewritten", "description": "The rewritten text.", "input_schema": {
    "type": "object", "properties": {"text": {"type": "string", "description": "The rewritten text only, plain text, same language."}},
    "required": ["text"]}}


def rewrite(item, action, text):
    from core import ai, conf
    from .writer import _context
    system = ("You edit marketing writing for a small business. Return only the rewritten passage as plain text: no quotes, no "
              "notes, no headings unless the original had them. US English. No clichés, no made-up facts.")
    prompt = f"{_context(item.client)}\n\n{REWRITE[action]}\n\nText:\n{text[:6000]}"
    out = ai._call_tool(conf.get("AI_MODEL_PROFILE"), system, prompt, REWRITE_TOOL, max_tokens=3000)
    return str(out.get("text", "")).strip()
