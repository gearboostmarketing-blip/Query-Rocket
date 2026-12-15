from django import template

from ..compute import money as _money

register = template.Library()


@register.filter
def money(cents):
    return _money(cents)


@register.filter
def dollars(cents):
    """For form fields: 45000 -> '450', 4550 -> '45.50'."""
    cents = int(cents or 0)
    return f"{cents // 100}" if cents % 100 == 0 else f"{cents / 100:.2f}"
