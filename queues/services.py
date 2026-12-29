
from django.db import transaction
from django.utils import timezone

from patients.models import Visit

from .models import (
    Department,
    QueueTicket,
    QueueEvent,
    QueueUndoAction,
)


# ============================================================
# 1. AUTHORIZATION AND VALIDATION
# ============================================================

def require_role(actor, allowed_roles, action):
    """Verify authentication, account status and permitted role."""

    if actor is None or not actor.is_authenticated:
        raise PermissionError("Authentication is required.")

    if not actor.is_active:
        raise PermissionError("This account is inactive.")

    if actor.role not in allowed_roles:
        raise PermissionError(
            f"User role '{actor.role}' is not authorized to {action}."
        )


def require_department_access(actor, department, action):
    """
    Restrict operational staff to their assigned department.

    System administrators have global administrative access.
    Clinical permissions are still controlled separately by role.
    """

    if actor.role == 'ADMIN':
        return

    if actor.assigned_department_id is None:
        raise PermissionError(
            "Your account has no assigned department. "
            "Contact the system administrator."
        )

    if actor.assigned_department_id != department.pk:
        raise PermissionError(
            f"You are not authorized to {action} in "
            f"{department.name}. Your assigned department is "
            f"{actor.assigned_department.name}."
        )


def get_active_department(department_id):
    """Retrieve an active department."""

    try:
        return Department.objects.get(
            pk=department_id,
            is_active=True,
        )
    except Department.DoesNotExist:
        raise ValueError(
            "The selected department does not exist or is inactive."
        )


def get_locked_ticket_and_department(ticket_id):
    """
    Lock the department first, then the ticket.

    This provides a consistent locking order for queue operations.
    """

    ticket_reference = (
        QueueTicket.objects
        .filter(pk=ticket_id)
        .values('department_id')
        .first()
    )

    if ticket_reference is None:
        raise ValueError("The requested queue ticket does not exist.")

    department = (
        Department.objects
        .select_for_update()
        .filter(pk=ticket_reference['department_id'])
        .first()
    )

    if department is None:
        raise ValueError("The ticket department does not exist.")

    ticket = (
        QueueTicket.objects
        .select_for_update()
        .get(pk=ticket_id)
    )

    return ticket, department


class NoWaitingTickets(Exception):
    """Raised when a department has no waiting patients."""


# ============================================================
# 2. CREATE QUEUE TICKET
# ============================================================

@transaction.atomic
def create_queue_ticket(visit_id, department_id, actor=None):

    require_role(
        actor,
        ['ADMIN', 'RECEPTIONIST', 'QUEUE_MANAGER'],
        'register a patient in the queue',
    )

    department = (
        Department.objects
        .select_for_update()
        .filter(pk=department_id, is_active=True)
        .first()
    )

    if department is None:
        raise ValueError(
            "The selected department does not exist or is inactive."
        )

    require_department_access(
        actor, department, 'register patients'
    )

    visit = (
        Visit.objects
        .select_for_update()
        .filter(pk=visit_id)
        .first()
    )

    if visit is None:
        raise ValueError("The selected patient visit does not exist.")

    if visit.status in [
        Visit.Status.COMPLETED,
        Visit.Status.CANCELLED,
    ]:
        raise ValueError(
            "Cannot create a queue ticket for a completed "
            "or cancelled visit."
        )

    existing_ticket = QueueTicket.objects.filter(
        visit=visit,
        department=department,
        status__in=[
            QueueTicket.Status.WAITING,
            QueueTicket.Status.CALLED,
            QueueTicket.Status.IN_SERVICE,
        ],
    ).exists()

    if existing_ticket:
        raise ValueError(
            "This visit already has an active ticket "
            "in the selected department."
        )

    ticket = QueueTicket.objects.create(
        visit=visit,
        department=department,
        priority=QueueTicket.Priority.ROUTINE,
        status=QueueTicket.Status.WAITING,
    )

    QueueEvent.objects.create(
        ticket=ticket,
        event_type=QueueEvent.EventType.CREATED,
        performed_by=actor,
        previous_status=None,
        new_status=ticket.status,
        previous_priority=None,
        new_priority=ticket.priority,
        description=(
            f"Ticket {ticket.ticket_number} created "
            f"for {department.name}."
        ),
    )

    return ticket


# ============================================================
# 3. CALL NEXT PATIENT — PRIORITY QUEUE + FIFO
# ============================================================

@transaction.atomic
def call_next_ticket(department_id, actor=None):

    require_role(
        actor,
        ['RECEPTIONIST', 'QUEUE_MANAGER'],
        'call the next patient',
    )

    department = (
        Department.objects
        .select_for_update()
        .filter(pk=department_id, is_active=True)
        .first()
    )

    if department is None:
        raise ValueError(
            "The selected department does not exist or is inactive."
        )

    require_department_access(
        actor, department, 'call patients'
    )

    ticket = (
        QueueTicket.objects
        .select_for_update()
        .filter(
            department=department,
            status=QueueTicket.Status.WAITING,
        )
        .order_by('-priority', 'created_at', 'id')
        .first()
    )

    if ticket is None:
        raise NoWaitingTickets(
            f"No waiting patients in {department.name}."
        )

    previous_status = ticket.status

    ticket.status = QueueTicket.Status.CALLED
    ticket.called_at = timezone.now()

    ticket.save(update_fields=['status', 'called_at'])

    QueueEvent.objects.create(
        ticket=ticket,
        event_type=QueueEvent.EventType.CALLED,
        performed_by=actor,
        previous_status=previous_status,
        new_status=ticket.status,
        description=(
            f"Ticket {ticket.ticket_number} called "
            f"for {department.name}."
        ),
    )

    return ticket


# ============================================================
# 4. START PATIENT SERVICE
# ============================================================

@transaction.atomic
def start_service(ticket_id, actor=None):

    require_role(
        actor,
        ['NURSE', 'DOCTOR', 'LABORATORY', 'PHARMACIST'],
        'start patient service',
    )

    ticket, department = get_locked_ticket_and_department(
        ticket_id
    )

    require_department_access(
        actor, department, 'start patient service'
    )

    if ticket.status != QueueTicket.Status.CALLED:
        raise ValueError(
            "Only called tickets can start service."
        )

    previous_status = ticket.status

    ticket.status = QueueTicket.Status.IN_SERVICE
    ticket.started_at = timezone.now()

    ticket.save(update_fields=['status', 'started_at'])

    QueueEvent.objects.create(
        ticket=ticket,
        event_type=QueueEvent.EventType.STARTED,
        performed_by=actor,
        previous_status=previous_status,
        new_status=ticket.status,
        description=(
            f"Patient service started for ticket "
            f"{ticket.ticket_number}."
        ),
    )

    return ticket


# ============================================================
# 5. COMPLETE PATIENT SERVICE
# ============================================================

@transaction.atomic
def complete_service(ticket_id, actor=None):

    require_role(
        actor,
        ['NURSE', 'DOCTOR', 'LABORATORY', 'PHARMACIST'],
        'complete patient service',
    )

    ticket, department = get_locked_ticket_and_department(
        ticket_id
    )

    require_department_access(
        actor, department, 'complete patient service'
    )

    if ticket.status != QueueTicket.Status.IN_SERVICE:
        raise ValueError(
            "Only tickets currently in service can be completed."
        )

    previous_status = ticket.status

    ticket.status = QueueTicket.Status.COMPLETED
    ticket.completed_at = timezone.now()

    ticket.save(update_fields=['status', 'completed_at'])

    QueueEvent.objects.create(
        ticket=ticket,
        event_type=QueueEvent.EventType.COMPLETED,
        performed_by=actor,
        previous_status=previous_status,
        new_status=ticket.status,
        description=(
            f"Patient service completed for ticket "
            f"{ticket.ticket_number}."
        ),
    )

    return ticket


# ============================================================
# 6. CHANGE CLINICAL PRIORITY
# ============================================================

@transaction.atomic
def change_ticket_priority(
    ticket_id,
    new_priority,
    actor=None,
    justification=None,
):

    require_role(
        actor,
        ['NURSE', 'DOCTOR'],
        'change clinical priority',
    )

    ticket, department = get_locked_ticket_and_department(
        ticket_id
    )

    require_department_access(
        actor, department, 'change clinical priority'
    )

    if not isinstance(justification, str) or not justification.strip():
        raise ValueError(
            "A clinical justification is required to change priority."
        )

    try:
        if isinstance(new_priority, bool):
            raise ValueError

        new_priority = int(new_priority)
    except (TypeError, ValueError):
        raise ValueError("Invalid priority value.")

    valid_priorities = [
        choice.value for choice in QueueTicket.Priority
    ]

    if new_priority not in valid_priorities:
        raise ValueError("Invalid priority value.")

    if ticket.status != QueueTicket.Status.WAITING:
        raise ValueError(
            "Priority can only be changed while a ticket is waiting."
        )

    previous_priority = ticket.priority

    if previous_priority == new_priority:
        return ticket

    ticket.priority = new_priority
    ticket.priority_set_by = actor

    ticket.save(
        update_fields=['priority', 'priority_set_by']
    )

    event = QueueEvent.objects.create(
        ticket=ticket,
        event_type=QueueEvent.EventType.PRIORITY_CHANGED,
        performed_by=actor,
        previous_priority=previous_priority,
        new_priority=new_priority,
        description=(
            f"Priority changed from {previous_priority} "
            f"to {new_priority}. "
            f"Clinical justification: {justification.strip()}"
        ),
    )

    QueueUndoAction.objects.create(
        department=department,
        original_event=event,
        created_by=actor,
    )

    return ticket


# ============================================================
# 7. LIFO ADMINISTRATIVE UNDO
# ============================================================

@transaction.atomic
def undo_latest_priority_change(department_id, actor=None):

    require_role(
        actor,
        ['ADMIN', 'QUEUE_MANAGER'],
        'undo a queue operation',
    )

    department = (
        Department.objects
        .select_for_update()
        .filter(pk=department_id)
        .first()
    )

    if department is None:
        raise ValueError("The selected department does not exist.")

    require_department_access(
        actor, department, 'undo queue operations'
    )

    action = (
        QueueUndoAction.objects
        .select_for_update()
        .filter(
            department=department,
            undone_at__isnull=True,
        )
        .order_by('-created_at', '-id')
        .first()
    )

    if action is None:
        raise ValueError(
            "There are no actions available to undo."
        )

    original_event = action.original_event

    if original_event.event_type != QueueEvent.EventType.PRIORITY_CHANGED:
        raise ValueError("This action type cannot be undone.")

    ticket = (
        QueueTicket.objects
        .select_for_update()
        .get(pk=original_event.ticket_id)
    )

    if ticket.status != QueueTicket.Status.WAITING:
        raise ValueError(
            "Cannot undo this action because the patient "
            "is no longer waiting."
        )

    previous_priority = ticket.priority
    restored_priority = original_event.previous_priority

    if restored_priority is None:
        raise ValueError(
            "Original priority information is missing."
        )

    ticket.priority = restored_priority
    ticket.priority_set_by = original_event.performed_by

    ticket.save(
        update_fields=['priority', 'priority_set_by']
    )

    QueueEvent.objects.create(
        ticket=ticket,
        event_type=QueueEvent.EventType.UNDO,
        performed_by=actor,
        previous_priority=previous_priority,
        new_priority=restored_priority,
        description=(
            f"Priority restored from {previous_priority} "
            f"to {restored_priority} through administrative undo. "
            f"Original event: {original_event.pk}."
        ),
    )

    action.undone_at = timezone.now()
    action.undone_by = actor

    action.save(
        update_fields=['undone_at', 'undone_by']
    )

    return ticket
