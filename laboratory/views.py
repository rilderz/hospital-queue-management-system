from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from audit.submissions import RepeatedSubmission
from clinical.services import get_care_url, is_under_doctor_care
from emergency.models import EmergencyCase
from patients.models import Visit
from queues.cancellation import require_confirmation

from . import services
from .forms import LabRequestForm, LabResultForm
from .models import LabRequest


def require_lab_role(user, roles):
    if not user.is_active or user.role not in roles:
        raise PermissionDenied(
            "You are not authorized to access laboratory records."
        )


def lab_requests():
    """Requests with their patient, flagged when an emergency is open."""

    return (
        LabRequest.objects
        .select_related('visit__patient', 'requested_by')
        .annotate(is_emergency=Exists(
            EmergencyCase.objects.open().filter(
                visit_id=OuterRef('visit_id')
            )
        ))
    )


@login_required
def dashboard(request):
    """Laboratory worklist. Administrators may look but not act."""

    require_lab_role(request.user, ['LABORATORY', 'ADMIN'])

    requests = lab_requests().order_by('-is_emergency', 'requested_at')

    return render(
        request,
        'laboratory/dashboard.html',
        {
            'pending': requests.filter(status=LabRequest.Status.PENDING),
            'in_progress': requests.filter(
                status=LabRequest.Status.IN_PROGRESS,
            ),
            'completed_today': requests.filter(
                completed_at__date=timezone.localdate(),
            ).order_by('-completed_at'),
        },
    )


@login_required
def my_requests(request):
    """Investigations requested by the signed-in doctor, newest first."""

    require_lab_role(request.user, ['DOCTOR'])

    paginator = Paginator(
        lab_requests()
        .filter(requested_by=request.user)
        .order_by('-requested_at'),
        20,
    )

    return render(
        request,
        'laboratory/my_requests.html',
        {'page_obj': paginator.get_page(request.GET.get('page'))},
    )


@login_required
def request_test(request, visit_id):
    """Request one or more investigations for the visit being treated."""

    require_lab_role(request.user, ['DOCTOR'])

    visit = get_object_or_404(
        Visit.objects.select_related('patient'), pk=visit_id
    )

    # Say so before the doctor fills in a form that would be refused.
    if request.method != 'POST' and not is_under_doctor_care(
        visit, request.user,
    ):
        messages.error(
            request,
            "Tests can be requested only while the patient is in an "
            "OPD consultation or has an open emergency case.",
        )
        return redirect('patient_detail', pk=visit.patient_id)

    form = LabRequestForm(request.POST or None)

    if request.method == 'POST' and form.is_valid():
        try:
            lab_request = services.request_test(
                visit_id=visit.pk,
                actor=request.user,
                submission_key=request.POST.get('submission_key'),
                **form.cleaned_data,
            )

        except RepeatedSubmission as error:
            messages.warning(request, str(error))
            return redirect('laboratory:request_test', visit_id=visit.pk)

        except (ValueError, PermissionError) as error:
            messages.error(request, str(error))

        else:
            messages.success(
                request, f"{lab_request.test_name} requested."
            )
            return redirect('laboratory:request_test', visit_id=visit.pk)

    return render(
        request,
        'laboratory/request_test.html',
        {
            'form': form,
            'visit': visit,
            'patient': visit.patient,
            'lab_requests': visit.lab_requests.all(),
            'care_url': get_care_url(visit),
        },
    )


@login_required
def detail(request, request_id):
    """Show a request. Laboratory staff record the result here."""

    require_lab_role(
        request.user, ['LABORATORY', 'DOCTOR', 'ADMIN']
    )

    lab_request = get_object_or_404(
        lab_requests().select_related(
            'started_by', 'completed_by', 'cancelled_by',
        ),
        pk=request_id,
    )
    form = LabResultForm(request.POST or None)

    if request.method == 'POST':
        require_lab_role(request.user, ['LABORATORY'])

        if form.is_valid():
            try:
                services.record_result(
                    lab_request.pk,
                    form.cleaned_data['result'],
                    request.user,
                )

            except (ValueError, PermissionError) as error:
                messages.error(request, str(error))

            else:
                messages.success(request, "Result recorded.")
                return redirect('laboratory:dashboard')

    return render(
        request,
        'laboratory/detail.html',
        {
            'lab_request': lab_request,
            'patient': lab_request.visit.patient,
            'form': form,
            'can_process': request.user.role == 'LABORATORY',
            'can_cancel': (
                lab_request.status == LabRequest.Status.PENDING
                and request.user.role == 'DOCTOR'
                and lab_request.requested_by_id == request.user.pk
            ),
        },
    )


@login_required
@require_POST
def start(request, request_id):
    require_lab_role(request.user, ['LABORATORY'])

    try:
        services.start_test(request_id, request.user)

    except (ValueError, PermissionError) as error:
        messages.error(request, str(error))
        return redirect('laboratory:dashboard')

    return redirect('laboratory:detail', request_id=request_id)


@login_required
@require_POST
def cancel(request, request_id):
    require_lab_role(request.user, ['DOCTOR'])

    try:
        require_confirmation(request.POST)
        lab_request = services.cancel_request(
            request_id, request.POST.get('reason', ''), request.user
        )
        messages.success(
            request,
            f"Laboratory request {lab_request.request_number} has been "
            f"cancelled.",
        )

    except (ValueError, PermissionError) as error:
        messages.error(request, str(error))

    return redirect('laboratory:detail', request_id=request_id)
