from django import template

register = template.Library()


@register.filter
def seconds(ms):
    """1840 -> '1.8s' for speed numbers."""
    try:
        return f"{int(ms) / 1000:.1f}s"
    except (TypeError, ValueError):
        return "–"


@register.simple_tag
def manual_fixes(issue):
    """Quiet "fix it yourself" shortcuts for issues a person can settle by picking a page: [(label, href)]."""
    from urllib.parse import urlencode
    if not issue.page_id:
        return []
    base = f"/sites/{issue.site_id}/fixes/?"
    if issue.code in ("links_broken", "links_redirect"):
        kind = "broken_link" if issue.code == "links_broken" else "redirected_link"
        return [(f"Fix {u.strip()} yourself", base + urlencode({"manual": kind, "page": issue.page_id, "target": u.strip()}) + "#add")
                for u in issue.detail.splitlines()[:10] if u.strip()]
    if issue.code in ("http_error",) and issue.page and issue.page.status_code in (404, 410):
        return [("Redirect it yourself", base + urlencode({"manual": "redirect_301", "from": issue.page.url}) + "#add")]
    if issue.code in ("orphan", "not_indexed") and issue.page and issue.page.path != "/":
        return [("Link to it yourself", base + urlencode({"manual": "internal_link", "to": issue.page.url}) + "#add")]
    if issue.code.startswith(("title_", "meta_")) and issue.page:
        return [("Write it yourself", f"/pages/{issue.page_id}/")]
    if getattr(issue, "state", "") == "person" and issue.page and issue.page.wp_object.startswith("post:"):
        number = issue.page.wp_object[5:]
        if number.isdigit():
            return [("Edit in WordPress", f"{issue.site.url.rstrip('/')}/wp-admin/post.php?post={number}&action=edit")]
    return []


@register.filter
def lookup(d, key):
    return d.get(key, key)
