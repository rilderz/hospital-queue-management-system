
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Exists, OuterRef, Prefetch
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from audit.activity import Action, describe_changes, record
from audit.submissions import (
    claim_submission,
    get_version,
    save_if_current,
)
from emergency.models import EmergencyCase
from queues.cancellation import REASON_MAX_LENGTH, require_confirmation
from queues.models import Department, QueueEvent, QueueTicket
from queues.services import create_queue_ticket

from . import services
from .forms import PatientRegistrationForm, VisitRegistrationForm
from .models import Patient, Visit
from .search import search_patients


def require_patient_access(user):
    """Ensure the user is active and authorized to access patient records."""

    allowed_roles = [
        'ADMIN',
        'RECEPTIONIST',
        'NURSE',
        'DOCTOR',
        'QUEUE_MANAGER',
    ]

    if not user.is_authenticated:
        raise PermissionDenied(
            "You must be logged in to access patient records."
        )

    if not user.is_active or user.role not in allowed_roles:
        raise PermissionDenied(
            "You are not authorized to access patient records."
        )


# Clinical records are not shown to reception or queue staff.
HISTORY_ROLES = ['ADMIN', 'DOCTOR', 'NURSE']

REGISTRATION_ROLES = ['ADMIN', 'RECEPTIONIST']


def require_registration_access(user):
    """Only active administrators and receptionists can register patients."""

    if (
        not user.is_authenticated
        or not user.is_active
        or user.role not in REGISTRATION_ROLES
    ):
        raise PermissionDenied(
            "You are not authorized to register patients or visits."
        )


class PossibleDuplicate(Exception):
    """Patients with the same name and date of birth already exist."""

    def __init__(self, patients):
        self.patients = patients


def find_same_person(data):
    return list(Patient.objects.filter(
        first_name__iexact=data['first_name'],
        last_name__iexact=data['last_name'],
        date_of_birth=data['date_of_birth'],
    ).order_by('created_at')[:5])


@login_required
def register_patient(request):
    """
    Register a new outpatient patient.

    When someone with the same name and date of birth is on record, the
    receptionist is shown them and must confirm this is another person.
    """

    require_registration_access(request.user)
    matches = []

    if request.method == 'POST':
        form = PatientRegistrationForm(request.POST)

        if form.is_valid():
            try:
                with transaction.atomic():
                    claim_submission(
                        request.POST.get('submission_key'), request.user
                    )
                    same = find_same_person(form.cleaned_data)
                    confirmed = request.POST.get('confirm_new') == 'yes'

                    if same and not confirmed:
                        raise PossibleDuplicate(same)

                    patient = form.save()
                    record(
                        Action.PATIENT_REGISTERED,
                        request.user,
                        request,
                        subject=patient.patient_number,
                        patient=patient,
                        summary=(
                            'Confirmed as a different person from '
                            + ', '.join(p.patient_number for p in same)
                            if same else ''
                        ),
                    )

            except PossibleDuplicate as found:
                matches = found.patients

            except ValueError as error:
                messages.warning(request, str(error))
                return redirect('patient_list')

            if not matches:
                messages.success(
                    request,
                    f"Patient {patient.patient_number} "
                    "was registered successfully."
                )

                return redirect(
                    'patient_detail',
                    pk=patient.pk,
                )

    else:
        form = PatientRegistrationForm()

    return render(
        request,
        'patients/patient_form.html',
        {
            'form': form,
            'matches': matches,
        },
    )


@login_required
@transaction.atomic
def edit_patient(request, pk):
    """Correct a patient's details. The old values stay in the history."""

    require_registration_access(request.user)
    patient = get_object_or_404(
        Patient.objects.select_for_update(), pk=pk
    )
    patient_number = patient.patient_number
    seen_version = request.POST.get('seen_version')
    opened_version = get_version(patient)
    form = PatientRegistrationForm(
        request.POST if request.method == 'POST' else None,
        instance=patient,
    )

    if request.method == 'POST':
        if form.is_valid() and not form.has_changed():
            messages.info(request, "Nothing was changed.")
            return redirect('patient_detail', pk=pk)

        if save_if_current(form, seen_version):
            record(
                Action.PATIENT_UPDATED,
                request.user,
                request,
                subject=patient_number,
                patient=patient,
                summary='Changed: ' + ', '.join(
                    form.fields[name].label for name in form.changed_data
                ),
                private_detail='\n'.join(describe_changes(form)),
            )
            messages.success(
                request, f"Patient {patient_number} has been updated."
            )
            return redirect('patient_detail', pk=pk)

    return render(
        request,
        'patients/patient_form.html',
        {
            'form': form,
            'patient': patient,
            'patient_number': patient_number,
            'seen_version': (
                opened_version if seen_version is None else seen_version
            ),
        },
    )


@login_required
def patient_list(request):
    """Display and search registered patients."""

    require_patient_access(request.user)

    search_query = request.GET.get('q', '').strip()

    patients = Patient.objects.filter(is_active=True)

    patients = search_patients(patients, search_query)
    patients = patients.order_by('-created_at')

    paginator = Paginator(patients, 15)

    page_obj = paginator.get_page(
        request.GET.get('page')
    )

    return render(
        request,
        'patients/patient_list.html',
        {
            'page_obj': page_obj,
            'search_query': search_query,
            'can_register': request.user.role in REGISTRATION_ROLES,
        },
    )


@login_required
def patient_detail(request, pk):
    """Display an individual patient's information and visit history."""

    require_patient_access(request.user)

    patient = get_object_or_404(
        Patient,
        pk=pk,
    )

    visits = patient.visits.all().order_by('-visit_date')

    return render(
        request,
        'patients/patient_detail.html',
        {
            'patient': patient,
            'visits': visits,
            'activity': (
                patient.activity.select_related('actor')[:10]
                if request.user.role in REGISTRATION_ROLES else []
            ),
            'can_register': request.user.role in REGISTRATION_ROLES,
            'can_view_history': request.user.role in HISTORY_ROLES,
        },
    )


def with_visit_records(visits, show_billing):
    """Load everything the visit records template displays."""

    visits = (
        visits
        .select_related(
            'registered_by',
            'closure__closed_by',
            'clinical_assessment__assessed_by',
            'consultation__doctor',
            'emergency_case__assigned_clinician',
            'bill',
        )
        .prefetch_related(
            Prefetch(
                'queue_tickets',
                QueueTicket.objects.select_related('department')
                .order_by('created_at'),
            ),
            # Priority changes and cancellations explain themselves.
            Prefetch(
                'queue_tickets__events',
                QueueEvent.objects.filter(event_type__in=[
                    QueueEvent.EventType.PRIORITY_CHANGED,
                    QueueEvent.EventType.CANCELLED,
                    QueueEvent.EventType.UNDO,
                ]).select_related('performed_by').order_by('created_at'),
                to_attr='notable_events',
            ),
            'emergency_case__events__performed_by',
            'lab_requests__requested_by',
            'lab_requests__completed_by',
            'lab_requests__cancelled_by',
            'prescriptions__cancelled_by',
            'prescriptions__prescribed_by',
            'prescriptions__items__dispensing_records__dispensed_by',
        )
    )

    if show_billing:
        visits = visits.prefetch_related('bill__items', 'bill__payments')

    return visits


@login_required
def patient_history(request, pk):
    """Everything recorded for a patient, newest visit first."""

    if not request.user.is_active or request.user.role not in HISTORY_ROLES:
        raise PermissionDenied(
            "You are not authorized to view clinical history."
        )

    patient = get_object_or_404(Patient, pk=pk)
    show_billing = request.user.role == 'ADMIN'

    visits = with_visit_records(
        patient.visits.order_by('-visit_date'), show_billing
    )

    return render(
        request,
        'patients/patient_history.html',
        {
            'patient': patient,
            'page': Paginator(visits, 10).get_page(request.GET.get('page')),
            'show_billing': show_billing,
        },
    )


@login_required
def visit_detail(request, patient_pk, visit_pk):
    """
    One visit, opened from the patient profile.

    Everyone who can open the profile sees the visit and its tickets.
    Clinical records and billing keep the same limits as patient history.
    """

    require_patient_access(request.user)

    show_clinical = request.user.role in HISTORY_ROLES
    show_billing = request.user.role == 'ADMIN'

    visit = get_object_or_404(
        with_visit_records(
            Visit.objects.select_related('patient'), show_billing
        ),
        pk=visit_pk,
        patient_id=patient_pk,
    )

    can_close = (
        request.user.role in services.CLOSE_ROLES
        and visit.status == Visit.Status.OPEN
    )

    return render(
        request,
        'patients/visit_detail.html',
        {
            'can_close': can_close,
            'blockers': (
                services.get_closure_blockers(visit) if can_close else []
            ),
            'closed_status': services.get_closed_status(visit).label,
            'reason_max_length': REASON_MAX_LENGTH,
            'visit': visit,
            'patient': visit.patient,
            'show_clinical': show_clinical,
            'show_billing': show_billing,
        },
    )


@login_required
@require_POST
def visit_close(request, patient_pk, visit_pk):
    """Close an open visit that has no queue ticket or unfinished care."""

    if (
        not request.user.is_active
        or request.user.role not in services.CLOSE_ROLES
    ):
        raise PermissionDenied("Only administrators can close a visit.")

    visit = get_object_or_404(Visit, pk=visit_pk, patient_id=patient_pk)

    try:
        require_confirmation(request.POST, 'closure')
        closure = services.close_visit(
            visit.pk, request.POST.get('reason', ''), request.user
        )
        messages.success(
            request,
            f"Visit {visit.visit_number} has been closed as "
            f"{closure.get_new_status_display().lower()}.",
        )

    except (ValueError, PermissionError) as error:
        messages.error(request, str(error))

    return redirect(
        'visit_detail', patient_pk=patient_pk, visit_pk=visit_pk
    )


def get_unfinished_visits(patient):
    """Open visits that no queue or emergency case is dealing with."""

    return patient.visits.filter(
        ~Exists(QueueTicket.objects.filter(
            visit=OuterRef('pk'),
            status__in=[
                QueueTicket.Status.WAITING,
                QueueTicket.Status.CALLED,
                QueueTicket.Status.IN_SERVICE,
            ],
        )),
        ~Exists(EmergencyCase.objects.open().filter(visit=OuterRef('pk'))),
        status=Visit.Status.OPEN,
    ).order_by('visit_date')


@login_required
def register_visit(request, patient_pk):
    """
    Register an outpatient visit.

    Every normal outpatient visit must enter the Triage queue first.
    OPD queue registration happens only after clinical triage is completed.
    """

    require_registration_access(request.user)

    patient = get_object_or_404(
        Patient,
        pk=patient_pk,
        is_active=True,
    )

    unfinished = list(get_unfinished_visits(patient))

    if request.method == 'POST':
        form = VisitRegistrationForm(request.POST)

        if (
            form.is_valid()
            and unfinished
            and request.POST.get('confirm_new') != 'yes'
        ):
            form.add_error(
                None, "Confirm that the patient needs another visit."
            )

        if form.is_valid():
            try:
                with transaction.atomic():

                    # Lock and retrieve the active Triage department.
                    triage_department = (
                        Department.objects
                        .select_for_update()
                        .filter(
                            code='TRIAGE',
                            is_active=True,
                        )
                        .first()
                    )

                    if triage_department is None:
                        raise ValueError(
                            "The Triage department is missing or inactive. "
                            "Please contact the system administrator."
                        )

                    # Create the outpatient visit.
                    visit = form.save(commit=False)
                    visit.patient = patient
                    visit.registered_by = request.user
                    visit.save()

                    # Every new outpatient visit starts in Triage.
                    ticket = create_queue_ticket(
                        visit_id=visit.pk,
                        department_id=triage_department.pk,
                        actor=request.user,
                    )

                    # Never commit a visit with an incorrectly routed ticket.
                    ticket.refresh_from_db(
                        fields=['department_id']
                    )

                    if ticket.department_id != triage_department.pk:
                        raise ValueError(
                            "The initial queue ticket was not assigned "
                            "to Triage. The visit registration has been "
                            "cancelled. Please contact the administrator."
                        )

                messages.success(
                    request,
                    (
                        f"Visit {visit.visit_number} registered successfully. "
                        f"Initial Triage ticket: {ticket.ticket_number}."
                    ),
                )

                return redirect(
                    'patient_detail',
                    pk=patient.pk,
                )

            except (PermissionError, ValueError) as error:
                messages.error(
                    request,
                    str(error),
                )

    else:
        form = VisitRegistrationForm()

    return render(
        request,
        'patients/visit_form.html',
        {
            'form': form,
            'patient': patient,
            'unfinished': unfinished,
        },
    )
