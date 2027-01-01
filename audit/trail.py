"""
The audit trail: who did what, from every history the system keeps.

Clinical wording and patient details are shown to administrators only,
because auditors do not see clinical records.
"""

from django.db.models import Q

from emergency.models import EmergencyCaseEvent
from patients.models import VisitClosure
from queues.models import QueueEvent, QueueTicket

from .models import ActivityLog


HIDDEN = 'Visible to administrators'
PRIORITIES = dict(QueueTicket.Priority.choices)
STATUSES = dict(QueueTicket.Status.choices)


def private(text, show_private):
    if not text:
        return ''

    return text if show_private else HIDDEN


def change(before, after, labels):
    if after is None:
        return ''

    after = labels.get(after, after)

    if before is None:
        return after

    return f'{labels.get(before, before)} \u2192 {after}'


def activity(period, staff, show_private):
    entries = ActivityLog.objects.filter(
        period.filter('created_at')
    ).select_related('actor')

    if staff:
        # Failed sign-ins have no member of staff, only a username.
        entries = entries.filter(
            Q(actor__username__icontains=staff)
            | Q(actor__isnull=True, subject__icontains=staff)
        )

    return ['Subject', 'Summary', 'Details', 'Address'], entries, lambda e: (
        e.created_at, e.actor, e.get_action_display(), [
            e.subject, e.summary,
            private(e.private_detail, show_private), e.address,
        ],
    )


def queue(period, staff, show_private):
    events = QueueEvent.objects.filter(
        period.filter('created_at'), performed_by__username__icontains=staff,
    ) if staff else QueueEvent.objects.filter(period.filter('created_at'))

    return [
        'Ticket', 'Department', 'Status', 'Priority', 'Details',
    ], events.select_related(
        'performed_by', 'ticket__department',
    ).order_by('-created_at', 'pk'), lambda e: (
        e.created_at, e.performed_by, e.get_event_type_display(), [
            e.ticket.ticket_number,
            e.ticket.department.name,
            change(e.previous_status, e.new_status, STATUSES),
            change(e.previous_priority, e.new_priority, PRIORITIES),
            private(e.description, show_private),
        ],
    )


def emergency(period, staff, show_private):
    events = EmergencyCaseEvent.objects.filter(period.filter('created_at'))

    if staff:
        events = events.filter(performed_by__username__icontains=staff)

    return ['Case', 'Details'], events.select_related(
        'performed_by', 'case',
    ), lambda e: (
        e.created_at, e.performed_by, e.get_event_type_display(), [
            e.case.case_number, private(e.description, show_private),
        ],
    )


def closures(period, staff, show_private):
    records = VisitClosure.objects.filter(period.filter('closed_at'))

    if staff:
        records = records.filter(closed_by__username__icontains=staff)

    return ['Visit', 'New Status', 'Reason'], records.select_related(
        'closed_by', 'visit',
    ), lambda c: (
        c.closed_at, c.closed_by, 'Visit closed', [
            c.visit.visit_number, c.get_new_status_display(), c.reason,
        ],
    )


SOURCES = {
    'activity': ('Staff Activity', activity),
    'queue': ('Queue Events', queue),
    'emergency': ('Emergency Events', emergency),
    'closures': ('Visit Closures', closures),
}
