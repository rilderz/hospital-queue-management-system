
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from queues.models import Department, QueueTicket, QueueEvent, QueueUndoAction
from queues.services import (
    change_ticket_priority,
    complete_service,
)

from .forms import TriageAssessmentForm
from .models import TriageAssessment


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
    """Display active Triage queue tickets."""

    require_triage_access(request.user)

    department = get_object_or_404(
        Department,
        code='TRIAGE',
        is_active=True,
    )

    tickets = (
        QueueTicket.objects
        .filter(
            department=department,
            status__in=[
                QueueTicket.Status.WAITING,
                QueueTicket.Status.CALLED,
                QueueTicket.Status.IN_SERVICE,
            ],
        )
        .select_related('visit__patient')
        .order_by('-priority', 'created_at', 'id')
    )

    return render(
        request,
        'clinical/triage_dashboard.html',
        {
            'department': department,
            'tickets': tickets,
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

                        # Lock both departments in ascending primary-key
                        # order before locking the queue ticket.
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

                        # Lock the ticket after department locks.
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

                        # Lock or create the assessment after the ticket.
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

                        new_priority = form.cleaned_data['priority']

                        # Apply the priority through the existing service.
                        # Its department and ticket locks are already held
                        # by this transaction.
                        if locked_ticket.priority != new_priority:
                            change_ticket_priority(
                                ticket_id=locked_ticket.pk,
                                new_priority=new_priority,
                                actor=request.user,
                                justification=justification.strip(),
                            )
                        else:
                            # Record who clinically confirmed the priority,
                            # even when it remains unchanged.
                            locked_ticket.priority_set_by = request.user
                            locked_ticket.save(
                                update_fields=['priority_set_by']
                            )

                        # Save the clinical assessment.
                        assessment = form.save(commit=False)
                        assessment.visit_id = locked_ticket.visit_id
                        assessment.assessed_by = request.user
                        assessment.is_completed = True
                        assessment.completed_at = timezone.now()
                        assessment.save()

                        # Complete Triage and create the OPD ticket.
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
        form = TriageAssessmentForm(
            instance=existing_assessment,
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
