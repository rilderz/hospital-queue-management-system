from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from audit.submissions import RepeatedSubmission
from patients.models import Patient
from queues.cancellation import require_confirmation
from queues.models import QueueTicket

from . import services
from .forms import (
    AssignClinicianForm,
    CaseNoteForm,
    CloseCaseForm,
    EmergencyRegistrationForm,
)
from .models import EmergencyCase


def require_emergency_role(user, roles):
    """Emergency access depends on role, not assigned department."""

    if not user.is_active or user.role not in roles:
        raise PermissionDenied(
            "You are not authorized to access emergency cases."
        )


@login_required
def dashboard(request):
    """Display open emergency cases and those closed today."""

    require_emergency_role(request.user, services.VIEW_ROLES)

    cases = EmergencyCase.objects.select_related(
        'visit__patient', 'assigned_clinician',
    )

    return render(
        request,
        'emergency/dashboard.html',
        {
            'open_cases': cases.open(),
            'closed_today': cases.filter(
                closed_at__date=timezone.localdate(),
            ).order_by('-closed_at'),
        },
    )


@login_required
def register(request, patient_pk):
    """Open an emergency case for a registered patient."""

    require_emergency_role(request.user, services.REGISTRATION_ROLES)

    patient = get_object_or_404(Patient, pk=patient_pk, is_active=True)
    form = EmergencyRegistrationForm(request.POST or None)
    tickets = QueueTicket.objects.filter(
        visit__patient=patient,
        status__in=[
            QueueTicket.Status.WAITING,
            QueueTicket.Status.CALLED,
            QueueTicket.Status.IN_SERVICE,
        ],
    )

    if request.method == 'POST' and form.is_valid():
        try:
            if tickets.exists():
                require_confirmation(request.POST)

            case = services.open_emergency_case(
                patient_id=patient.pk,
                presenting_problem=form.cleaned_data['presenting_problem'],
                actor=request.user,
            )

        except (ValueError, PermissionError) as error:
            messages.error(request, str(error))

        else:
            messages.success(
                request,
                f"Emergency case {case.case_number} opened.",
            )

            if request.user.role in services.CLINICAL_ROLES:
                return redirect('emergency:detail', case_id=case.pk)

            return redirect('patient_detail', pk=patient.pk)

    return render(
        request,
        'emergency/register.html',
        {'form': form, 'patient': patient, 'tickets': tickets},
    )


def render_case(request, case, **bound_forms):
    """Render the case page, keeping any form that failed validation."""

    context = {
        'case': case,
        'visit': case.visit,
        'patient': case.visit.patient,
        'events': case.events.select_related('performed_by'),
        'lab_requests': case.visit.lab_requests.all(),
        'prescriptions': case.visit.prescriptions.prefetch_related('items'),
        'is_open': case.status != EmergencyCase.Status.CLOSED,
        'can_act': request.user.role in services.CLINICAL_ROLES,
        'can_close': request.user.role == 'DOCTOR',
        'next_statuses': [
            (status.value, status.label)
            for status in services.STATUS_TRANSITIONS[case.status]
        ],
        'assign_form': AssignClinicianForm(
            initial={'clinician': case.assigned_clinician_id},
        ),
        'note_form': CaseNoteForm(),
        'close_form': CloseCaseForm(),
    }
    context.update(bound_forms)

    return render(request, 'emergency/detail.html', context)


def get_case(case_id):
    return get_object_or_404(
        EmergencyCase.objects.select_related(
            'visit__patient', 'assigned_clinician', 'closed_by',
        ),
        pk=case_id,
    )


@login_required
def detail(request, case_id):
    require_emergency_role(request.user, services.VIEW_ROLES)
    return render_case(request, get_case(case_id))


def apply_action(request, case_id, operation, success, **bound_forms):
    """Run one service operation, then return to the case page."""

    try:
        operation()

    except RepeatedSubmission as error:
        messages.warning(request, str(error))
        return redirect('emergency:detail', case_id=case_id)

    except (ValueError, PermissionError) as error:
        messages.error(request, str(error))
        # Re-render so text the clinician typed is not lost.
        return render_case(request, get_case(case_id), **bound_forms)

    messages.success(request, success)
    return redirect('emergency:detail', case_id=case_id)


@login_required
@require_POST
def assign(request, case_id):
    require_emergency_role(request.user, services.CLINICAL_ROLES)
    form = AssignClinicianForm(request.POST)

    if not form.is_valid():
        return render_case(request, get_case(case_id), assign_form=form)

    return apply_action(
        request,
        case_id,
        lambda: services.assign_clinician(
            case_id, form.cleaned_data['clinician'], request.user,
        ),
        "Clinician assigned.",
    )


@login_required
@require_POST
def change_status(request, case_id):
    require_emergency_role(request.user, services.CLINICAL_ROLES)

    return apply_action(
        request,
        case_id,
        lambda: services.change_case_status(
            case_id, request.POST.get('status'), request.user,
        ),
        "Case status updated.",
    )


@login_required
@require_POST
def add_note(request, case_id):
    require_emergency_role(request.user, services.CLINICAL_ROLES)
    form = CaseNoteForm(request.POST)

    if not form.is_valid():
        return render_case(request, get_case(case_id), note_form=form)

    return apply_action(
        request,
        case_id,
        lambda: services.add_case_note(
            case_id, form.cleaned_data['note'], request.user,
            submission_key=request.POST.get('submission_key'),
        ),
        "Clinical note added.",
        note_form=form,
    )


@login_required
@require_POST
def close(request, case_id):
    require_emergency_role(request.user, ['DOCTOR'])
    form = CloseCaseForm(request.POST)

    if not form.is_valid():
        return render_case(request, get_case(case_id), close_form=form)

    return apply_action(
        request,
        case_id,
        lambda: services.close_case(
            case_id,
            form.cleaned_data['outcome'],
            form.cleaned_data['summary'],
            request.user,
        ),
        "Emergency case and visit closed.",
        close_form=form,
    )
