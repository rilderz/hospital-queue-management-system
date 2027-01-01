from django.db import transaction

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


@transaction.atomic
def save_consultation(ticket_id, actor, data, complete=False):
    """
    Save a doctor's consultation for the visit behind an OPD ticket.

    With complete=True the ticket and its visit are closed in the same
    transaction, so a failure leaves neither half-finished.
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
    ) or Consultation(visit_id=ticket.visit_id)

    for field in CONSULTATION_FIELDS:
        setattr(consultation, field, data.get(field, ''))

    consultation.doctor = actor
    consultation.save()

    if complete:
        complete_service(ticket_id=ticket.pk, actor=actor)

    return consultation
