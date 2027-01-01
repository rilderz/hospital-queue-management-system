from django.db import transaction
from django.utils import timezone

from audit.submissions import claim_submission
from clinical.services import is_under_doctor_care
from patients.models import Visit
from queues.cancellation import clean_reason, require_cancellable
from queues.services import require_role

from .models import LabRequest


@transaction.atomic
def request_test(
    visit_id, test_name, clinical_reason='', actor=None,
    submission_key=None,
):

    require_role(
        actor, ['DOCTOR'], 'request laboratory investigations'
    )

    if not isinstance(test_name, str) or not test_name.strip():
        raise ValueError("Enter the investigation required.")

    claim_submission(submission_key, actor)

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


def get_locked_request(request_id, expected_status=None, message=''):
    lab_request = (
        LabRequest.objects
        .select_for_update()
        .filter(pk=request_id)
        .first()
    )

    if lab_request is None:
        raise ValueError("The laboratory request does not exist.")

    if expected_status and lab_request.status != expected_status:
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


@transaction.atomic
def cancel_request(request_id, reason, actor=None):
    """Withdraw a request the laboratory has not started."""

    require_role(
        actor, ['DOCTOR'], 'cancel laboratory requests'
    )

    reason = clean_reason(reason, 'laboratory request')
    lab_request = get_locked_request(request_id)

    if lab_request.requested_by_id != actor.pk:
        raise PermissionError(
            "Only the requesting doctor can cancel this laboratory request."
        )

    require_cancellable(
        lab_request, 'laboratory request', [LabRequest.Status.PENDING]
    )
    lab_request.mark_cancelled(reason, actor)

    return lab_request
