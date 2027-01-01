from django.db import transaction
from django.utils import timezone

from audit.submissions import claim_submission
from patients.models import Patient, Visit
from queues.models import Department, QueueEvent, QueueTicket
from queues.services import require_role

from .models import EmergencyCase, EmergencyCaseEvent


REGISTRATION_ROLES = ['ADMIN', 'RECEPTIONIST', 'NURSE', 'DOCTOR']
CLINICAL_ROLES = ['NURSE', 'DOCTOR']

# Administrators may look but not act.
VIEW_ROLES = CLINICAL_ROLES + ['ADMIN']

# Closing is a separate operation because it also closes the visit.
STATUS_TRANSITIONS = {
    EmergencyCase.Status.WAITING: [
        EmergencyCase.Status.IN_TREATMENT,
    ],
    EmergencyCase.Status.IN_TREATMENT: [
        EmergencyCase.Status.OBSERVATION,
    ],
    EmergencyCase.Status.OBSERVATION: [
        EmergencyCase.Status.IN_TREATMENT,
    ],
    EmergencyCase.Status.CLOSED: [],
}


def record_event(case, event_type, actor, description):
    return EmergencyCaseEvent.objects.create(
        case=case,
        event_type=event_type,
        performed_by=actor,
        description=description,
    )


def require_text(value, message):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(message)

    return value.strip()


@transaction.atomic
def open_emergency_case(patient_id, presenting_problem, actor=None):
    """
    Open an emergency case and take the patient out of ordinary queues.

    A patient who is already queueing keeps their current visit, with
    any triage or consultation notes. Otherwise a new visit is created.
    """

    require_role(
        actor, REGISTRATION_ROLES, 'register an emergency case'
    )

    presenting_problem = require_text(
        presenting_problem, "Describe the presenting problem."
    )

    # Every queue operation locks its departments first, in this order.
    # Holding them all stops the patient moving between queues meanwhile.
    list(Department.objects.select_for_update().order_by('pk'))

    patient = (
        Patient.objects
        .select_for_update()
        .filter(pk=patient_id, is_active=True)
        .first()
    )

    if patient is None:
        raise ValueError("The selected patient does not exist.")

    open_case = (
        EmergencyCase.objects.open()
        .filter(visit__patient=patient)
        .first()
    )

    if open_case is not None:
        raise ValueError(
            f"This patient already has an open emergency case: "
            f"{open_case.case_number}."
        )

    tickets = list(
        QueueTicket.objects
        .select_for_update()
        .filter(
            visit__patient=patient,
            status__in=[
                QueueTicket.Status.WAITING,
                QueueTicket.Status.CALLED,
                QueueTicket.Status.IN_SERVICE,
            ],
        )
        .order_by('-created_at')
    )

    if tickets:
        visit = Visit.objects.select_for_update().get(
            pk=tickets[0].visit_id
        )
    else:
        visit = Visit.objects.create(
            patient=patient,
            reason_for_visit=presenting_problem[:500],
            registered_by=actor,
        )

    case = EmergencyCase.objects.create(
        visit=visit,
        presenting_problem=presenting_problem,
        registered_by=actor,
    )

    for ticket in tickets:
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
                f"Ticket {ticket.ticket_number} cancelled: patient "
                f"moved to emergency case {case.case_number}."
            ),
        )

    # Any other queued visit is superseded by the emergency visit.
    superseded_ids = {ticket.visit_id for ticket in tickets} - {visit.pk}

    for other in Visit.objects.select_for_update().filter(
        pk__in=superseded_ids
    ):
        other.status = Visit.Status.CANCELLED
        other.save(update_fields=['status', 'updated_at'])

    description = f"Emergency registered: {presenting_problem}"

    if tickets:
        description += " Removed from queue: " + ", ".join(
            ticket.ticket_number for ticket in tickets
        ) + "."

    record_event(
        case,
        EmergencyCaseEvent.EventType.REGISTERED,
        actor,
        description,
    )

    return case


def get_locked_open_case(case_id):
    """Lock a case that can still be changed."""

    case = (
        EmergencyCase.objects
        .select_for_update()
        .filter(pk=case_id)
        .first()
    )

    if case is None:
        raise ValueError("The emergency case does not exist.")

    if case.status == EmergencyCase.Status.CLOSED:
        raise ValueError("This emergency case is already closed.")

    return case


def set_clinician(case, clinician, actor):
    case.assigned_clinician = clinician
    case.save(update_fields=['assigned_clinician'])

    record_event(
        case,
        EmergencyCaseEvent.EventType.ASSIGNED,
        actor,
        f"Assigned to {clinician.get_full_name() or clinician.username}.",
    )


@transaction.atomic
def assign_clinician(case_id, clinician, actor=None):

    require_role(actor, CLINICAL_ROLES, 'assign an emergency case')

    if not clinician.is_active or clinician.role not in CLINICAL_ROLES:
        raise ValueError(
            "Emergency cases can only be assigned to active nurses "
            "and doctors."
        )

    case = get_locked_open_case(case_id)

    if case.assigned_clinician_id != clinician.pk:
        set_clinician(case, clinician, actor)

    return case


@transaction.atomic
def change_case_status(case_id, new_status, actor=None):

    require_role(actor, CLINICAL_ROLES, 'update an emergency case')

    case = get_locked_open_case(case_id)

    if new_status not in STATUS_TRANSITIONS[case.status]:
        raise ValueError(
            "That status change is not allowed. Refresh the case "
            "and try again."
        )

    previous_label = case.get_status_display()
    case.status = new_status

    if (
        new_status == EmergencyCase.Status.IN_TREATMENT
        and case.treatment_started_at is None
    ):
        case.treatment_started_at = timezone.now()

    case.save(update_fields=['status', 'treatment_started_at'])

    record_event(
        case,
        EmergencyCaseEvent.EventType.STATUS_CHANGED,
        actor,
        f"{previous_label} to {case.get_status_display()}.",
    )

    # Whoever begins treating an unassigned patient takes the case.
    if case.assigned_clinician_id is None:
        set_clinician(case, actor, actor)

    return case


@transaction.atomic
def add_case_note(case_id, note, actor=None, submission_key=None):

    require_role(actor, CLINICAL_ROLES, 'record emergency notes')
    note = require_text(note, "The clinical note is empty.")
    claim_submission(submission_key, actor)
    case = get_locked_open_case(case_id)

    return record_event(
        case, EmergencyCaseEvent.EventType.NOTE, actor, note
    )


@transaction.atomic
def close_case(case_id, outcome, summary, actor=None):
    """Close the case and its visit together."""

    require_role(actor, ['DOCTOR'], 'close an emergency case')

    if outcome not in EmergencyCase.Outcome.values:
        raise ValueError("Select a valid outcome.")

    summary = require_text(summary, "A closing summary is required.")
    case = get_locked_open_case(case_id)
    visit = Visit.objects.select_for_update().get(pk=case.visit_id)

    case.status = EmergencyCase.Status.CLOSED
    case.outcome = outcome
    case.closing_summary = summary
    case.closed_at = timezone.now()
    case.closed_by = actor
    case.save(update_fields=[
        'status', 'outcome', 'closing_summary', 'closed_at', 'closed_by',
    ])

    visit.status = Visit.Status.COMPLETED
    visit.completed_at = case.closed_at
    visit.save(update_fields=['status', 'completed_at', 'updated_at'])

    record_event(
        case,
        EmergencyCaseEvent.EventType.CLOSED,
        actor,
        f"{case.get_outcome_display()}. {summary}",
    )

    return case
