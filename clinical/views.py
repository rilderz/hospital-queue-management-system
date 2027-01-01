from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from audit.submissions import RepeatedSubmission, get_version
from queues.models import Department, QueueTicket
from queues.services import (
    NoWaitingTickets,
    call_next_ticket,
    change_ticket_priority,
    require_seen_priority,
    complete_service,
    start_service,
)

from .forms import ConsultationForm, TriageAssessmentForm
from .models import Consultation, TriageAssessment
from .services import NewerNotes, save_consultation

def require_triage_access(user):
    """Allow only active nurses and doctors assigned to Triage."""

    if not user.is_active:
        raise PermissionDenied("Your account is inactive.")

    if user.role not in ['NURSE', 'DOCTOR']:
        raise PermissionDenied(
            "Only authorized nurses and doctors can perform clinical triage."
        )

    if (
        user.assigned_department_id is None
        or user.assigned_department.code != 'TRIAGE'
    ):
        raise PermissionDenied(
            "You must be assigned to the Triage department."
        )

@login_required
def triage_dashboard(request):
    """Display active Triage tickets and accurate queue statistics."""

    require_triage_access(request.user)

    department = get_object_or_404(
        Department,
        code='TRIAGE',
        is_active=True,
    )

    active_tickets = QueueTicket.objects.filter(
        department=department,
        status__in=[
            QueueTicket.Status.WAITING,
            QueueTicket.Status.CALLED,
            QueueTicket.Status.IN_SERVICE,
        ],
    )

    tickets = (
        active_tickets
        .select_related('visit__patient')
        .order_by('-priority', 'created_at', 'id')
    )

    total_active = active_tickets.count()

    waiting_count = active_tickets.filter(
        status=QueueTicket.Status.WAITING
    ).count()

    called_count = active_tickets.filter(
        status=QueueTicket.Status.CALLED
    ).count()

    in_service_count = active_tickets.filter(
        status=QueueTicket.Status.IN_SERVICE
    ).count()

    waiting_called_count = waiting_count + called_count

    return render(
        request,
        'clinical/triage_dashboard.html',
        {
            'department': department,
            'tickets': tickets,
            'total_active': total_active,
            'waiting_count': waiting_count,
            'called_count': called_count,
            'waiting_called_count': waiting_called_count,
            'in_service_count': in_service_count,
        },
    )

@login_required
def triage_assessment(request, ticket_id):
    """Complete a clinical assessment and route the patient to OPD."""

    require_triage_access(request.user)

    ticket = get_object_or_404(
        QueueTicket.objects.select_related(
            'visit',
            'visit__patient',
            'department',
        ),
        pk=ticket_id,
        department__code='TRIAGE',
    )

    existing_assessment = TriageAssessment.objects.filter(
        visit=ticket.visit,
    ).first()

    if existing_assessment and existing_assessment.is_completed:
        messages.info(
            request,
            "This patient's triage assessment has already been completed."
        )
        return redirect('clinical:triage_dashboard')

    if ticket.status != QueueTicket.Status.IN_SERVICE:
        messages.error(
            request,
            "The patient must be in service before assessment."
        )
        return redirect('clinical:triage_dashboard')

    if request.method == 'POST':
        form = TriageAssessmentForm(
            request.POST,
            instance=existing_assessment,
        )

        if form.is_valid():

            justification = form.cleaned_data.get(
                'priority_justification', ''
            )

            if not justification or not justification.strip():
                form.add_error(
                    'priority_justification',
                    "Clinical justification is required."
                )

            else:
                try:
                    with transaction.atomic():

                        opd_department = Department.objects.filter(
                            code='OPD',
                            is_active=True,
                        ).first()

                        if opd_department is None:
                            raise ValueError(
                                "The General Outpatient department is "
                                "missing or inactive."
                            )

                        department_ids = sorted([
                            ticket.department_id,
                            opd_department.pk,
                        ])

                        locked_departments = list(
                            Department.objects
                            .select_for_update()
                            .filter(pk__in=department_ids)
                            .order_by('pk')
                        )

                        if len(locked_departments) != len(
                            set(department_ids)
                        ):
                            raise ValueError(
                                "A required department is unavailable."
                            )

                        locked_ticket = (
                            QueueTicket.objects
                            .select_for_update()
                            .get(pk=ticket.pk)
                        )

                        if locked_ticket.department_id != ticket.department_id:
                            raise ValueError(
                                "The ticket department has changed."
                            )

                        if locked_ticket.status != QueueTicket.Status.IN_SERVICE:
                            raise ValueError(
                                "The ticket is no longer in service."
                            )

                        assessment = (
                            TriageAssessment.objects
                            .select_for_update()
                            .filter(visit_id=locked_ticket.visit_id)
                            .first()
                        )

                        if assessment and assessment.is_completed:
                            raise ValueError(
                                "This assessment has already been completed."
                            )

                        # Not the priority this page was opened with:
                        # ask the nurse to look at it again.
                        require_seen_priority(
                            locked_ticket, request.POST.get('seen_priority')
                        )

                        new_priority = form.cleaned_data['priority']

                        if locked_ticket.priority != new_priority:
                            change_ticket_priority(
                                ticket_id=locked_ticket.pk,
                                new_priority=new_priority,
                                actor=request.user,
                                justification=justification.strip(),
                            )
                        else:
                            locked_ticket.priority_set_by = request.user
                            locked_ticket.save(
                                update_fields=['priority_set_by']
                            )

                        assessment = form.save(commit=False)
                        assessment.visit_id = locked_ticket.visit_id
                        assessment.assessed_by = request.user
                        assessment.is_completed = True
                        assessment.completed_at = timezone.now()
                        assessment.save()

                        complete_service(
                            ticket_id=locked_ticket.pk,
                            actor=request.user,
                        )

                        opd_ticket = QueueTicket.objects.filter(
                            visit_id=locked_ticket.visit_id,
                            department=opd_department,
                            status=QueueTicket.Status.WAITING,
                        ).order_by('-created_at').first()

                        if opd_ticket is None:
                            raise ValueError(
                                "The Triage ticket was completed, but "
                                "the OPD ticket could not be confirmed."
                            )

                    messages.success(
                        request,
                        (
                            "Triage assessment completed successfully. "
                            f"Patient routed to OPD with ticket "
                            f"{opd_ticket.ticket_number}."
                        ),
                    )

                    return redirect('clinical:triage_dashboard')

                except (ValueError, PermissionError) as error:
                    messages.error(request, str(error))

    else:
        # Start from the ticket's priority so that a patient already
        # marked urgent is not downgraded by an untouched field.
        form = TriageAssessmentForm(
            instance=existing_assessment,
            initial={'priority': ticket.priority},
        )

    return render(
        request,
        'clinical/triage_assessment.html',
        {
            'form': form,
            'ticket': ticket,
            'patient': ticket.visit.patient,
            'assessment': existing_assessment,
        },
    )


# ============================================================
# DOCTOR CONSULTATIONS
# ============================================================

def require_consultation_access(user):
    """Allow only active doctors assigned to General Outpatient."""

    if not user.is_active or user.role != 'DOCTOR':
        raise PermissionDenied(
            "Only doctors can access outpatient consultations."
        )

    if (
        user.assigned_department_id is None
        or user.assigned_department.code != 'OPD'
    ):
        raise PermissionDenied(
            "You must be assigned to the General Outpatient department."
        )


@login_required
def consultation_dashboard(request):
    """Display the doctor's OPD queue and today's completed patients."""

    require_consultation_access(request.user)

    department = request.user.assigned_department

    tickets = (
        QueueTicket.objects
        .filter(department=department)
        .select_related('visit__patient')
    )

    active_tickets = list(
        tickets
        .filter(status__in=[
            QueueTicket.Status.WAITING,
            QueueTicket.Status.CALLED,
            QueueTicket.Status.IN_SERVICE,
        ])
        .order_by('-priority', 'created_at', 'id')
    )

    return render(
        request,
        'clinical/consultation_dashboard.html',
        {
            'department': department,
            'tickets': active_tickets,
            'waiting_count': sum(
                ticket.status == QueueTicket.Status.WAITING
                for ticket in active_tickets
            ),
            'completed_today': tickets.filter(
                status=QueueTicket.Status.COMPLETED,
                completed_at__date=timezone.localdate(),
            ).order_by('-completed_at'),
        },
    )


@login_required
@require_POST
def consultation_call_next(request):
    """Call the next waiting OPD patient."""

    require_consultation_access(request.user)

    try:
        ticket = call_next_ticket(
            department_id=request.user.assigned_department_id,
            actor=request.user,
            submission_key=request.POST.get('submission_key'),
        )
        messages.success(
            request,
            f"Patient ticket {ticket.ticket_number} has been called.",
        )

    except NoWaitingTickets:
        messages.warning(request, "There are no waiting patients.")

    except RepeatedSubmission as error:
        messages.warning(request, str(error))

    except (ValueError, PermissionError) as error:
        messages.error(request, str(error))

    return redirect('clinical:consultation_dashboard')


@login_required
@require_POST
def consultation_start(request, ticket_id):
    """Start service for a called patient and open the consultation."""

    require_consultation_access(request.user)

    try:
        start_service(ticket_id=ticket_id, actor=request.user)

    except (ValueError, PermissionError) as error:
        messages.error(request, str(error))
        return redirect('clinical:consultation_dashboard')

    return redirect('clinical:consultation', ticket_id=ticket_id)


@login_required
def consultation(request, ticket_id):
    """Record a consultation, or show it read-only once completed."""

    require_consultation_access(request.user)

    ticket = get_object_or_404(
        QueueTicket.objects.select_related('visit__patient'),
        pk=ticket_id,
        department__code='OPD',
    )
    visit = ticket.visit

    can_edit = ticket.status == QueueTicket.Status.IN_SERVICE

    if not can_edit and ticket.status != QueueTicket.Status.COMPLETED:
        messages.error(
            request,
            "The patient must be in service before consultation."
        )
        return redirect('clinical:consultation_dashboard')

    record = (
        Consultation.objects
        .select_related('doctor')
        .filter(visit=visit)
        .first()
    )
    form = None
    newer_notes = None
    seen_version = request.POST.get('seen_version', get_version(record))

    if request.method == 'POST':
        action = request.POST.get('action')
        completing = action == 'complete'

        # Validate against a separate instance; the service reloads and
        # locks the stored record before writing.
        form = ConsultationForm(request.POST, completing=completing)

        if form.is_valid():
            try:
                save_consultation(
                    ticket_id=ticket.pk,
                    actor=request.user,
                    data=form.cleaned_data,
                    complete=completing,
                    seen_version=request.POST.get('seen_version'),
                )

            except NewerNotes as error:
                messages.error(request, str(error))
                newer_notes = error.consultation
                seen_version = get_version(newer_notes)

            except (ValueError, PermissionError) as error:
                messages.error(request, str(error))

            else:
                if completing:
                    messages.success(
                        request,
                        f"Consultation completed. Visit "
                        f"{visit.visit_number} is now closed.",
                    )
                    return redirect('clinical:consultation_dashboard')

                messages.success(request, "Consultation notes saved.")

                if action == 'request_lab':
                    return redirect(
                        'laboratory:request_test', visit_id=visit.pk
                    )

                if action == 'prescribe':
                    return redirect(
                        'pharmacy:prescribe', visit_id=visit.pk
                    )

                return redirect(
                    'clinical:consultation', ticket_id=ticket.pk
                )

    elif can_edit:
        form = ConsultationForm(instance=record)

    return render(
        request,
        'clinical/consultation.html',
        {
            'form': form,
            'can_edit': can_edit,
            'newer_notes': newer_notes,
            'seen_version': seen_version,
            'ticket': ticket,
            'visit': visit,
            'patient': visit.patient,
            'consultation': record,
            'triage': (
                TriageAssessment.objects
                .select_related('assessed_by')
                .filter(visit=visit)
                .first()
            ),
            'lab_requests': visit.lab_requests.all(),
            'prescriptions': (
                visit.prescriptions.prefetch_related('items')
            ),
            'previous_consultations': (
                Consultation.objects
                .filter(visit__patient=visit.patient)
                .exclude(visit=visit)
                .select_related('visit', 'doctor')
                .prefetch_related(
                    'visit__lab_requests',
                    'visit__prescriptions__items',
                )
                .order_by('-consulted_at')[:5]
            ),
        },
    )
