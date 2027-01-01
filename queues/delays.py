"""
Finding tickets that have waited too long.

This only reads tickets. Staff decide what to do about a delay.
"""

from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from .models import QueueTicket


def get_limits():
    """Minutes allowed in each status. A limit of 0 is switched off."""

    return {
        QueueTicket.Status.WAITING: settings.QUEUE_WAITING_WARNING_MINUTES,
        QueueTicket.Status.CALLED: settings.QUEUE_CALLED_WARNING_MINUTES,
    }


def delayed(prefix=''):
    """A filter for delayed tickets. prefix reaches them from a relation."""

    now = timezone.now()
    matches = Q(pk__in=[])

    for status, field in [
        (QueueTicket.Status.WAITING, 'created_at'),
        (QueueTicket.Status.CALLED, 'called_at'),
    ]:
        minutes = get_limits()[status]

        if minutes > 0:
            matches |= Q(**{
                f'{prefix}status': status,
                f'{prefix}{field}__lte': now - timedelta(minutes=minutes),
            })

    return matches


def get_age(ticket):
    """When a ticket entered its current wait, and if that is too long."""

    since = {
        QueueTicket.Status.WAITING: ticket.created_at,
        QueueTicket.Status.CALLED: ticket.called_at,
    }.get(ticket.status)

    if since is None:
        return None

    minutes = get_limits()[ticket.status]

    return {
        'since': since,
        'is_delayed': (
            minutes > 0
            and timezone.now() - since >= timedelta(minutes=minutes)
        ),
    }
