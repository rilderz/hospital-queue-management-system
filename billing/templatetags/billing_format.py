from django import template

register = template.Library()


@register.filter
def kes(value):
    """Format an amount of money, for example KES 1,250.00."""

    return f"KES {value or 0:,.2f}"
