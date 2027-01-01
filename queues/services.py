from django.db import transaction
from django.utils import timezone

from audit.submissions import claim_submission
from patients.models import Visit

from .cancellation import clean_reason, require_cancellable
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

    All queue operations use this consistent lock ordering.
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
        .filter(pk=ticket_id)
        .first()
    )

    if ticket is None:
        raise ValueError("The requested queue ticket does not exist.")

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

    # Every outpatient starts in Triage, whichever desk the
    # receptionist works at.
    is_reception_intake_to_triage = (
        actor.role == 'RECEPTIONIST'
        and department.code == 'TRIAGE'
    )

    if not is_reception_intake_to_triage:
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

    from emergency.models import EmergencyCase

    if EmergencyCase.objects.open().filter(
        visit__patient_id=visit.patient_id,
    ).exists():
        raise ValueError(
            "This patient has an open emergency case and cannot "
            "join an ordinary queue."
        )

    # One patient, one place in the hospital's queues at a time.
    existing_ticket = QueueTicket.objects.filter(
        visit__patient_id=visit.patient_id,
        status__in=[
            QueueTicket.Status.WAITING,
            QueueTicket.Status.CALLED,
            QueueTicket.Status.IN_SERVICE,
        ],
    ).select_related('department').first()

    if existing_ticket is not None:
        raise ValueError(
            f"This patient is already in the "
            f"{existing_ticket.department.name} queue with ticket "
            f"{existing_ticket.ticket_number}. Complete or cancel "
            f"that ticket first."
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
def call_next_ticket(department_id, actor=None, submission_key=None):

    require_role(
        actor,
        ['RECEPTIONIST', 'QUEUE_MANAGER', 'DOCTOR'],
        'call the next patient',
    )

    claim_submission(submission_key, actor)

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

    # Doctors call their own consultation patients only. Calling in
    # other departments remains a reception/queue-manager duty.
    if actor.role == 'DOCTOR' and department.code != 'OPD':
        raise PermissionError(
            "Doctors can only call patients in the "
            "General Outpatient department."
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

    if department.code in ['TRIAGE', 'OPD']:
        require_role(
            actor,
            ['NURSE', 'DOCTOR'],
            f'start patient service in {department.name}',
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
# CANCEL A TICKET (PATIENT LEFT OR DID NOT RESPOND)
# ============================================================

CANCEL_ROLES = [
    'ADMIN', 'RECEPTIONIST', 'QUEUE_MANAGER', 'NURSE', 'DOCTOR',
]

# Reception cannot end a visit that clinical staff have started.
CANCEL_IN_SERVICE_ROLES = ['ADMIN', 'QUEUE_MANAGER', 'NURSE', 'DOCTOR']


@transaction.atomic
def cancel_ticket(ticket_id, reason, actor=None):
    """End the visit of a patient who left before being seen to."""

    require_role(actor, CANCEL_ROLES, 'cancel a queue ticket')

    reason = clean_reason(reason, 'ticket')
    ticket, department = get_locked_ticket_and_department(ticket_id)

    require_department_access(actor, department, 'cancel tickets')

    require_cancellable(ticket, 'ticket', [
        QueueTicket.Status.WAITING,
        QueueTicket.Status.CALLED,
        QueueTicket.Status.IN_SERVICE,
    ])

    if ticket.status == QueueTicket.Status.IN_SERVICE:
        require_role(
            actor, CANCEL_IN_SERVICE_ROLES, 'cancel a ticket in service'
        )

    visit = Visit.objects.select_for_update().get(pk=ticket.visit_id)
    previous_status = ticket.status

    ticket.status = QueueTicket.Status.CANCELLED
    ticket.save(update_fields=['status'])

    QueueEvent.objects.create(
        ticket=ticket,
        event_type=QueueEvent.EventType.CANCELLED,
        performed_by=actor,
        previous_status=previous_status,
        new_status=ticket.status,
        description=(
            f"Ticket {ticket.ticket_number} cancelled: {reason}"
        ),
    )

    has_active_ticket = QueueTicket.objects.filter(
        visit=visit,
        status__in=[
            QueueTicket.Status.WAITING,
            QueueTicket.Status.CALLED,
            QueueTicket.Status.IN_SERVICE,
        ],
    ).exists()

    if not has_active_ticket:
        visit.status = Visit.Status.CANCELLED
        visit.save(update_fields=['status', 'updated_at'])

    return ticket


# ============================================================
# 5. COMPLETE PATIENT SERVICE
# ============================================================

def get_visit_ready_for_closure(ticket, actor):
    """
    Lock and return the visit that an OPD ticket is about to close.

    Must run inside complete_service's transaction, after the department
    and ticket are locked. Raises when the visit cannot be closed yet.
    """

    from clinical.models import Consultation

    require_role(
        actor, ['DOCTOR'], 'complete an outpatient consultation'
    )

    consultation = (
        Consultation.objects
        .select_for_update()
        .filter(visit_id=ticket.visit_id)
        .first()
    )

    if consultation is None or not consultation.diagnosis.strip():
        raise ValueError(
            "A doctor's consultation with a diagnosis is required "
            "before completing the OPD ticket."
        )

    visit = Visit.objects.select_for_update().get(pk=ticket.visit_id)

    if visit.status in [
        Visit.Status.COMPLETED,
        Visit.Status.CANCELLED,
    ]:
        raise ValueError(
            "This visit has already been completed or cancelled."
        )

    has_other_active_ticket = (
        QueueTicket.objects
        .filter(
            visit=visit,
            status__in=[
                QueueTicket.Status.WAITING,
                QueueTicket.Status.CALLED,
                QueueTicket.Status.IN_SERVICE,
            ],
        )
        .exclude(pk=ticket.pk)
        .exists()
    )

    if has_other_active_ticket:
        raise ValueError(
            "This visit still has an active ticket in another queue."
        )

    return visit


@transaction.atomic
def complete_service(ticket_id, actor=None):

    require_role(
        actor,
        ['NURSE', 'DOCTOR', 'LABORATORY', 'PHARMACIST'],
        'complete patient service',
    )

    # Find the ticket's department.
    ticket_reference = (
        QueueTicket.objects
        .filter(pk=ticket_id)
        .values('department_id', 'visit_id')
        .first()
    )

    if ticket_reference is None:
        raise ValueError("The requested queue ticket does not exist.")

    department_id = ticket_reference['department_id']

    # Determine whether this is a Triage ticket.
    triage_reference = Department.objects.filter(
        pk=department_id,
        code='TRIAGE',
    ).exists()

    department_ids = [department_id]

    opd_department_id = None

    if triage_reference:
        opd_department_id = (
            Department.objects
            .filter(code='OPD', is_active=True)
            .values_list('pk', flat=True)
            .first()
        )

        if opd_department_id is None:
            raise ValueError(
                "The General Outpatient department is missing "
                "or inactive. Contact the system administrator."
            )

        department_ids.append(opd_department_id)

    # Lock departments in a consistent order before locking tickets.
    locked_departments = list(
        Department.objects
        .select_for_update()
        .filter(pk__in=department_ids)
        .order_by('pk')
    )

    departments_by_id = {
        department.pk: department
        for department in locked_departments
    }

    department = departments_by_id.get(department_id)

    if department is None or not department.is_active:
        raise ValueError(
            "The ticket department does not exist or is inactive."
        )

    opd_department = None

    if triage_reference:
        opd_department = departments_by_id.get(opd_department_id)

        if opd_department is None or not opd_department.is_active:
            raise ValueError(
                "The General Outpatient department is unavailable."
            )

    # Lock the ticket after the department records.
    ticket = (
        QueueTicket.objects
        .select_for_update()
        .filter(pk=ticket_id)
        .first()
    )

    if ticket is None:
        raise ValueError("The requested queue ticket does not exist.")

    require_department_access(
        actor, department, 'complete patient service'
    )

    if ticket.status != QueueTicket.Status.IN_SERVICE:
        raise ValueError(
            "Only tickets currently in service can be completed."
        )

    consultation_visit = None

    if department.code == 'OPD':
        consultation_visit = get_visit_ready_for_closure(ticket, actor)

    triage_assessment = None

    if triage_reference:
        from clinical.models import TriageAssessment

        triage_assessment = (
            TriageAssessment.objects
            .select_for_update()
            .filter(visit_id=ticket.visit_id)
            .first()
        )

        if triage_assessment is None:
            raise ValueError(
                "A clinical triage assessment is required "
                "before completing the Triage ticket."
            )

        if not triage_assessment.is_completed:
            raise ValueError(
                "The clinical triage assessment has not been completed."
            )

        if triage_assessment.completed_at is None:
            raise ValueError(
                "The assessment completion timestamp is missing."
            )

        if triage_assessment.assessed_by_id is None:
            raise ValueError(
                "The assessment must have an assigned clinical assessor."
            )

        if triage_assessment.priority != ticket.priority:
            raise ValueError(
                "The assessment priority does not match the "
                "Triage ticket priority. Manual review is required."
            )

        # Lock the visit before creating the next department's ticket.
        visit = (
            Visit.objects
            .select_for_update()
            .filter(pk=ticket.visit_id)
            .first()
        )

        if visit is None:
            raise ValueError("The patient visit no longer exists.")

        if visit.status in [
            Visit.Status.COMPLETED,
            Visit.Status.CANCELLED,
        ]:
            raise ValueError(
                "Cannot route a completed or cancelled visit."
            )

        existing_opd_ticket = QueueTicket.objects.filter(
            visit=visit,
            department=opd_department,
            status__in=[
                QueueTicket.Status.WAITING,
                QueueTicket.Status.CALLED,
                QueueTicket.Status.IN_SERVICE,
            ],
        ).exists()

        if existing_opd_ticket:
            raise ValueError(
                "An active OPD ticket already exists for this visit."
            )

    # Complete the current ticket.
    previous_status = ticket.status

    ticket.status = QueueTicket.Status.COMPLETED
    ticket.completed_at = timezone.now()

    ticket.save(
        update_fields=['status', 'completed_at']
    )

    QueueEvent.objects.create(
        ticket=ticket,
        event_type=QueueEvent.EventType.COMPLETED,
        performed_by=actor,
        previous_status=previous_status,
        new_status=ticket.status,
        description=(
            f"Patient service completed for ticket "
            f"{ticket.ticket_number}."
            + (
                f" Visit {consultation_visit.visit_number} completed."
                if consultation_visit is not None else ""
            )
        ),
    )

    # Finishing the OPD consultation closes the whole visit.
    if consultation_visit is not None:
        consultation_visit.status = Visit.Status.COMPLETED
        consultation_visit.completed_at = ticket.completed_at
        consultation_visit.save(
            update_fields=['status', 'completed_at', 'updated_at']
        )

    # Automatically route completed Triage visits to OPD.
    if triage_assessment is not None:

        opd_ticket = QueueTicket.objects.create(
            visit=visit,
            department=opd_department,
            priority=triage_assessment.priority,
            priority_set_by=triage_assessment.assessed_by,
            status=QueueTicket.Status.WAITING,
        )

        QueueEvent.objects.create(
            ticket=opd_ticket,
            event_type=QueueEvent.EventType.CREATED,
            performed_by=actor,
            previous_status=None,
            new_status=opd_ticket.status,
            previous_priority=None,
            new_priority=opd_ticket.priority,
            description=(
                f"OPD ticket {opd_ticket.ticket_number} "
                f"automatically created after completion of "
                f"Triage ticket {ticket.ticket_number}. "
                f"Clinical priority: {triage_assessment.get_priority_display()}."
            ),
        )

    return ticket





@transaction.atomic
def change_ticket_priority(
    ticket_id,
    new_priority,
    actor=None,
    justification=None,
    seen_priority=None,
):
    """
    Change a Triage ticket's priority and record why.

    seen_priority is what the page showed. The change is refused if a
    colleague has altered the priority since.
    """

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

    if department.code != 'TRIAGE':
        raise ValueError(
            "Clinical triage priority can only be changed "
            "on a Triage department ticket."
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

    if ticket.status not in [
        QueueTicket.Status.WAITING,
        QueueTicket.Status.IN_SERVICE,
    ]:
        raise ValueError(
            "Priority can only be changed while a Triage "
            "ticket is waiting or in service."
        )

    previous_priority = ticket.priority

    if previous_priority == new_priority:
        return ticket

    require_seen_priority(ticket, seen_priority)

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




def require_seen_priority(ticket, seen_priority):
    """Refuse to replace a priority the member of staff has not seen."""

    if seen_priority not in (None, '', str(ticket.priority)):
        raise ValueError(
            f"This patient's priority was changed to "
            f"{ticket.get_priority_display()} after you opened the page. "
            f"Check it and try again."
        )


# ============================================================
# 7. LIFO ADMINISTRATIVE UNDO
# ============================================================

def get_undoable_actions(department):
    """Priority changes that can still be undone, latest first."""

    return QueueUndoAction.objects.filter(
        department=department,
        undone_at__isnull=True,
        original_event__ticket__status=QueueTicket.Status.WAITING,
    ).order_by('-created_at', '-id')


@transaction.atomic
def undo_latest_priority_change(
    department_id, actor=None, seen_action=None,
):
    """
    Undo the latest priority change in a department.

    Lock order:
        1. Department
        2. Queue ticket
        3. Undo action

    LIFO order applies among patients who are still waiting. Once a
    patient is called, their priority change is settled: it can no
    longer be undone, and it does not block other patients' changes.
    Original audit events are preserved.

    seen_action is the latest change when the page was opened. Without
    it, two people undoing together would undo two different changes.
    """

    require_role(
        actor,
        ['ADMIN', 'QUEUE_MANAGER'],
        'undo a queue operation',
    )

    # 1. Lock the department first.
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

    # 2. Find the latest un-undone action.
    # The department lock serializes normal queue service operations.
    latest_action_reference = (
        get_undoable_actions(department)
        .values('pk', 'original_event__ticket_id')
        .first()
    )

    if latest_action_reference is None:
        raise ValueError(
            "There are no priority changes available to undo."
        )

    if seen_action not in (None, str(latest_action_reference['pk'])):
        raise ValueError(
            "The latest priority change is not the one shown when you "
            "opened this page. Check the queue and try again."
        )

    # 3. Lock the affected ticket after locking the department.
    ticket = (
        QueueTicket.objects
        .select_for_update()
        .filter(
            pk=latest_action_reference['original_event__ticket_id']
        )
        .first()
    )

    if ticket is None:
        raise ValueError(
            "The ticket associated with the latest undo action "
            "no longer exists."
        )

    # 4. Lock the undo action after the ticket.
    action = (
        QueueUndoAction.objects
        .select_for_update()
        .select_related('original_event')
        .filter(
            pk=latest_action_reference['pk'],
            department=department,
            undone_at__isnull=True,
        )
        .first()
    )

    if action is None:
        raise ValueError(
            "The latest undo action has already been processed. "
            "Refresh the queue and try again."
        )

    original_event = action.original_event

    if original_event.event_type != QueueEvent.EventType.PRIORITY_CHANGED:
        raise ValueError(
            "The latest action is not a reversible priority change."
        )

    # Confirm the action still belongs to the locked ticket.
    if original_event.ticket_id != ticket.pk:
        raise ValueError(
            "The undo action and ticket do not match."
        )

    if ticket.status != QueueTicket.Status.WAITING:
        raise ValueError(
            "The latest priority change cannot be undone because "
            "its patient is no longer waiting."
        )

    previous_priority = ticket.priority
    restored_priority = original_event.previous_priority

    if restored_priority is None:
        raise ValueError(
            "Original priority information is missing."
        )

    # Prevent overwriting a priority that no longer matches
    # the state recorded by the original priority-change event.
    if ticket.priority != original_event.new_priority:
        raise ValueError(
            "The patient's current priority does not match the "
            "latest recorded priority change. Manual review is required."
        )

    # 5. Restore the previous priority.
    ticket.priority = restored_priority

    # Credit whoever set the restored priority, not the person whose
    # change is being undone. Nobody set the default priority.
    standing_action = (
        QueueUndoAction.objects
        .filter(
            original_event__ticket=ticket,
            undone_at__isnull=True,
        )
        .exclude(pk=action.pk)
        .select_related('original_event__performed_by')
        .order_by('-created_at', '-id')
        .first()
    )
    ticket.priority_set_by = (
        standing_action.original_event.performed_by
        if standing_action is not None else None
    )

    ticket.save(
        update_fields=['priority', 'priority_set_by']
    )

    # 6. Append a compensating audit event.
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

    # 7. Mark the original undo action as processed.
    action.undone_at = timezone.now()
    action.undone_by = actor

    action.save(
        update_fields=['undone_at', 'undone_by']
    )

    return ticket
