
from django.db import transaction
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render

from queues.services import create_queue_ticket
from .forms import PatientRegistrationForm, VisitRegistrationForm
from .models import Patient
from queues.models import Department


def require_patient_access(user):
    allowed_roles = [
        'ADMIN',
        'RECEPTIONIST',
        'NURSE',
        'DOCTOR',
        'QUEUE_MANAGER',
    ]

    if not user.is_active or user.role not in allowed_roles:
        raise PermissionDenied(
            "You are not authorized to access patient records."
        )


@login_required
def register_patient(request):
    """Register a new outpatient patient."""

    if request.user.role not in ['ADMIN', 'RECEPTIONIST']:
        raise PermissionDenied(
            "You are not authorized to register patients."
        )

    if request.method == 'POST':
        form = PatientRegistrationForm(request.POST)

        if form.is_valid():
            patient = form.save()

            messages.success(
                request,
                f"Patient {patient.patient_number} "
                "was registered successfully."
            )

            return redirect('patient_detail', pk=patient.pk)

    else:
        form = PatientRegistrationForm()

    return render(
        request,
        'patients/patient_form.html',
        {'form': form},
    )


@login_required
def patient_list(request):
    """Display and search registered patients."""

    require_patient_access(request.user)

    search_query = request.GET.get('q', '').strip()

    patients = Patient.objects.filter(is_active=True)

    if search_query:
        patients = patients.filter(
            Q(patient_number__icontains=search_query)
            | Q(first_name__icontains=search_query)
            | Q(middle_name__icontains=search_query)
            | Q(last_name__icontains=search_query)
            | Q(phone_number__icontains=search_query)
        )

    patients = patients.order_by('-created_at')

    paginator = Paginator(patients, 15)

    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    return render(
        request,
        'patients/patient_list.html',
        {
            'page_obj': page_obj,
            'search_query': search_query,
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
        },
    )


@login_required
def register_visit(request, patient_pk):
    """Register an outpatient visit and create its initial Triage ticket."""

    if request.user.role not in ['ADMIN', 'RECEPTIONIST']:
        raise PermissionDenied(
            "You are not authorized to register outpatient visits."
        )

    patient = get_object_or_404(
        Patient,
        pk=patient_pk,
        is_active=True,
    )

    if request.method == 'POST':
        form = VisitRegistrationForm(request.POST)

        if form.is_valid():
            try:
                with transaction.atomic():
                    department = (
                        Department.objects
                        .select_for_update()
                        .filter(code='TRIAGE', is_active=True)
                        .first()
                    )

                    if department is None:
                        raise ValueError(
                            "The Triage department is missing or inactive. "
                            "Please contact the system administrator."
                        )

                    visit = form.save(commit=False)
                    visit.patient = patient
                    visit.registered_by = request.user
                    visit.save()

                    ticket = create_queue_ticket(
                        visit_id=visit.pk,
                        department_id=department.pk,
                        actor=request.user,
                    )

                messages.success(
                    request,
                    f"Visit {visit.visit_number} registered successfully. "
                    f"Initial Triage ticket: {ticket.ticket_number}."
                )

                return redirect(
                    'patient_detail',
                    pk=patient.pk,
                )

            except (PermissionError, ValueError) as error:
                messages.error(request, str(error))

    else:
        form = VisitRegistrationForm()

    return render(
        request,
        'patients/visit_form.html',
        {
            'form': form,
            'patient': patient,
        },
    )
