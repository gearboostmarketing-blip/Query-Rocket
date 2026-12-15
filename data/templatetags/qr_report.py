from django import template

register = template.Library()


@register.filter
def fmt(n, kind=""):
    """Show a report number: money (cents) as dollars, averages with one decimal, counts with commas."""
    if not isinstance(n, dict):
        return n
    v = n.get("now" if kind != "before" else "before") or 0
    if n.get("money"):
        return f"${v / 100:,.0f}"
    if n.get("avg"):
        return f"{v:,.1f}"
    return f"{v:,.0f}"


@register.filter
def dollars(cents):
    return f"${(cents or 0) / 100:,.0f}"
