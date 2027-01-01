from django.db import transaction
from django.utils import timezone

from emergency.models import EmergencyCase
from patients.models import Visit
from queues.models import QueueTicket
from queues.services import require_role

from .models import LabRequest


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


@transaction.atomic
def request_test(visit_id, test_name, clinical_reason='', actor=None):

    require_role(
        actor, ['DOCTOR'], 'request laboratory investigations'
    )

    if not isinstance(test_name, str) or not test_name.strip():
        raise ValueError("Enter the investigation required.")

    # Closing a visit takes this same lock, so a request cannot slip in
    # while the visit is being completed.
    visit = (
        Visit.objects
        .select_for_update()
        .filter(pk=visit_id)
        .first()
    )

    if visit is None:
        raise ValueError("The patient visit does not exist.")

    if not is_under_doctor_care(visit, actor):
        raise ValueError(
            "Investigations can only be requested while the patient is "
            "in an OPD consultation or has an open emergency case."
        )

    return LabRequest.objects.create(
        visit=visit,
        test_name=test_name.strip(),
        clinical_reason=clinical_reason.strip(),
        requested_by=actor,
    )


def get_locked_request(request_id, expected_status, message):
    lab_request = (
        LabRequest.objects
        .select_for_update()
        .filter(pk=request_id)
        .first()
    )

    if lab_request is None:
        raise ValueError("The laboratory request does not exist.")

    if lab_request.status != expected_status:
        raise ValueError(message)

    return lab_request


@transaction.atomic
def start_test(request_id, actor=None):

    require_role(
        actor, ['LABORATORY'], 'process laboratory requests'
    )

    lab_request = get_locked_request(
        request_id,
        LabRequest.Status.PENDING,
        "Only pending requests can be started.",
    )

    lab_request.status = LabRequest.Status.IN_PROGRESS
    lab_request.started_by = actor
    lab_request.started_at = timezone.now()
    lab_request.save(
        update_fields=['status', 'started_by', 'started_at']
    )

    return lab_request


@transaction.atomic
def record_result(request_id, result, actor=None):
    """
    Record the result and complete the request.

    Allowed after the visit closes, since results can arrive later.
    """

    require_role(
        actor, ['LABORATORY'], 'record laboratory results'
    )

    if not isinstance(result, str) or not result.strip():
        raise ValueError("Enter the laboratory result.")

    lab_request = get_locked_request(
        request_id,
        LabRequest.Status.IN_PROGRESS,
        "Results can only be recorded for a request in progress.",
    )

    lab_request.status = LabRequest.Status.COMPLETED
    lab_request.result = result.strip()
    lab_request.completed_by = actor
    lab_request.completed_at = timezone.now()
    lab_request.save(
        update_fields=['status', 'result', 'completed_by', 'completed_at']
    )

    return lab_request
