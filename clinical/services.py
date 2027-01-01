from django.db import transaction
from django.urls import reverse

from audit.submissions import get_version
from emergency.models import EmergencyCase
from queues.models import QueueTicket
from queues.services import (
    complete_service,
    get_locked_ticket_and_department,
    require_department_access,
    require_role,
)

from .models import Consultation


CONSULTATION_FIELDS = [
    'history',
    'examination',
    'diagnosis',
    'treatment_plan',
    'follow_up',
]


class NewerNotes(ValueError):
    """The notes were saved by someone else since the page was opened."""

    def __init__(self, consultation):
        self.consultation = consultation
        super().__init__(
            "These notes were changed after you opened this page. "
            "Nothing was saved."
        )


def is_under_doctor_care(visit, doctor):
    """True while a doctor is treating the visit in OPD or Emergency."""

    if EmergencyCase.objects.open().filter(visit=visit).exists():
        return True

    return QueueTicket.objects.filter(
        visit=visit,
        department__code='OPD',
        department_id=doctor.assigned_department_id,
        status=QueueTicket.Status.IN_SERVICE,
    ).exists()


def get_care_url(visit):
    """Where the doctor returns to after requesting tests."""

    case = EmergencyCase.objects.filter(visit=visit).first()

    if case is not None:
        return reverse('emergency:detail', args=[case.pk])

    ticket = QueueTicket.objects.filter(
        visit=visit,
        department__code='OPD',
        status=QueueTicket.Status.IN_SERVICE,
    ).first()

    if ticket is not None:
        return reverse('clinical:consultation', args=[ticket.pk])

    return reverse('patient_detail', args=[visit.patient_id])


@transaction.atomic
def save_consultation(
    ticket_id, actor, data, complete=False, seen_version=None,
):
    """
    Save a doctor's consultation for the visit behind an OPD ticket.

    With complete=True the ticket and its visit are closed in the same
    transaction, so a failure leaves neither half-finished.

    seen_version is the version of the notes the page was opened with.
    Newer notes raise NewerNotes instead of being overwritten.
    """

    require_role(actor, ['DOCTOR'], 'record a consultation')

    ticket, department = get_locked_ticket_and_department(ticket_id)

    require_department_access(
        actor, department, 'record a consultation'
    )

    if department.code != 'OPD':
        raise ValueError(
            "Consultations can only be recorded on an OPD ticket."
        )

    if ticket.status != QueueTicket.Status.IN_SERVICE:
        raise ValueError(
            "Consultations can only be recorded while the patient "
            "is in service."
        )

    consultation = (
        Consultation.objects
        .select_for_update()
        .filter(visit_id=ticket.visit_id)
        .first()
    )

    # Sending the same text again, as a double click does, is harmless.
    if (
        seen_version not in (None, get_version(consultation))
        and any(
            getattr(consultation, field, '') != data.get(field, '')
            for field in CONSULTATION_FIELDS
        )
    ):
        raise NewerNotes(consultation)

    consultation = consultation or Consultation(visit_id=ticket.visit_id)

    for field in CONSULTATION_FIELDS:
        setattr(consultation, field, data.get(field, ''))

    consultation.doctor = actor
    consultation.save()

    if complete:
        complete_service(ticket_id=ticket.pk, actor=actor)

    return consultation
