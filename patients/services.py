from django.db import transaction
from django.utils import timezone

from emergency.models import EmergencyCase
from laboratory.models import LabRequest
from pharmacy.models import Prescription
from queues.cancellation import clean_reason
from queues.models import QueueTicket
from queues.services import require_role

from .models import Visit, VisitClosure


CLOSE_ROLES = ['ADMIN']


def has_diagnosis(visit):
    consultation = getattr(visit, 'consultation', None)

    return bool(consultation and consultation.diagnosis.strip())


def get_closed_status(visit):
    """Only a visit with a recorded diagnosis counts as completed."""

    if has_diagnosis(visit):
        return Visit.Status.COMPLETED

    return Visit.Status.CANCELLED


def get_closure_blockers(visit):
    """Everything that staff must finish before the visit can be closed."""

    if visit.status != Visit.Status.OPEN:
        return [f"The visit is {visit.get_status_display().lower()}."]

    blockers = []

    if visit.queue_tickets.filter(status__in=[
        QueueTicket.Status.WAITING,
        QueueTicket.Status.CALLED,
        QueueTicket.Status.IN_SERVICE,
    ]).exists():
        blockers.append("The visit has an active queue ticket.")

    if EmergencyCase.objects.open().filter(visit=visit).exists():
        blockers.append("The visit has an open emergency case.")

    triage = getattr(visit, 'clinical_assessment', None)

    if triage is not None and not triage.is_completed:
        blockers.append("The triage assessment is not completed.")

    if not has_diagnosis(visit):
        if getattr(visit, 'consultation', None) is not None:
            blockers.append("The consultation has no diagnosis.")
        elif triage is not None and triage.is_completed:
            blockers.append(
                "The patient was assessed at triage but has no consultation."
            )

    if visit.lab_requests.filter(status__in=[
        LabRequest.Status.PENDING, LabRequest.Status.IN_PROGRESS,
    ]).exists():
        blockers.append("A laboratory request is unfinished.")

    if visit.prescriptions.filter(status__in=[
        Prescription.Status.PENDING, Prescription.Status.PARTIAL,
    ]).exists():
        blockers.append("A prescription is not fully dispensed.")

    return blockers


@transaction.atomic
def close_visit(visit_id, reason, actor=None):
    """
    Close an open visit that was left behind with nothing outstanding.

    Tickets and clinical records are not touched. Anything that adds work
    to a visit locks the visit first, so none can slip in meanwhile.
    """

    require_role(actor, CLOSE_ROLES, 'close a visit')
    reason = clean_reason(reason, 'visit', action='close')

    visit = Visit.objects.select_for_update().filter(pk=visit_id).first()

    if visit is None:
        raise ValueError("The patient visit does not exist.")

    blockers = get_closure_blockers(visit)

    if blockers:
        raise ValueError(
            "This visit cannot be closed. " + " ".join(blockers)
        )

    previous_status = visit.status
    visit.status = get_closed_status(visit)
    fields = ['status', 'updated_at']

    if visit.status == Visit.Status.COMPLETED:
        visit.completed_at = timezone.now()
        fields.append('completed_at')

    visit.save(update_fields=fields)

    return VisitClosure.objects.create(
        visit=visit,
        closed_by=actor,
        reason=reason,
        previous_status=previous_status,
        new_status=visit.status,
    )
