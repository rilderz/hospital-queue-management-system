from django import template

from queues.delays import delayed, get_age, get_limits
from queues.models import QueueTicket

register = template.Library()


@register.inclusion_tag('queues/_ticket_age.html')
def ticket_age(ticket):
    """How long a waiting or called ticket has been in that state."""

    return {'ticket': ticket, 'age': get_age(ticket)}


@register.inclusion_tag('queues/_delay_warning.html')
def delay_warning(department):
    """A notice when a department has delayed tickets."""

    limits = get_limits()

    return {
        'count': QueueTicket.objects.filter(
            delayed(), department=department,
        ).count(),
        'waiting_limit': limits[QueueTicket.Status.WAITING],
        'called_limit': limits[QueueTicket.Status.CALLED],
    }
