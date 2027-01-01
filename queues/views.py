
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from audit.submissions import RepeatedSubmission

from .cancellation import require_confirmation
from .models import Department, QueueTicket
from .services import (
    CANCEL_IN_SERVICE_ROLES,
    CANCEL_ROLES,
    NoWaitingTickets,
    call_next_ticket,
    cancel_ticket,
    start_service,
    complete_service,
    change_ticket_priority,
    get_undoable_actions,
    undo_latest_priority_change,
)


def queue_redirect(department_id):
    """Return to the selected department queue."""
    if department_id and department_id.isdecimal():
        return redirect(f'/queues/?department={department_id}')

    return redirect('queues:dashboard')


@login_required
def queue_dashboard(request):
    queue_roles = {
        'ADMIN',
        'RECEPTIONIST',
        'QUEUE_MANAGER',
        'NURSE',
        'DOCTOR',
        'LABORATORY',
        'PHARMACIST',
    }

    if request.user.role not in queue_roles:
        raise PermissionDenied(
            'You are not authorized to view department queues.'
        )

    departments = Department.objects.filter(is_active=True)
    if request.user.role != 'ADMIN':
        if request.user.assigned_department_id is None:
            raise PermissionDenied(
                'Your account has no assigned department.'
            )
        departments = departments.filter(
            pk=request.user.assigned_department_id
        )

    department_id = request.GET.get('department', '').strip()
    department = None

    if department_id:
        # Department IDs are integer primary keys. Never pass an arbitrary
        # query string (for example, a department code like "OPD") to the
        # ORM, where it can raise a ValueError during integer conversion.
        if department_id.isdecimal():
            department = departments.filter(pk=int(department_id)).first()

        if department is None:
            messages.warning(
                request,
                'That department selection is invalid or unavailable. '
                'Showing a department you can access.',
            )

    if department is None:
        # The queryset is already restricted to the assigned department for
        # non-admins, so fallback cannot reveal another department.
        department = departments.first()

    waiting_tickets = QueueTicket.objects.none()
    called_tickets = QueueTicket.objects.none()
    in_service_tickets = QueueTicket.objects.none()

    if department:
        waiting_tickets = (
            QueueTicket.objects
            .filter(
                department=department,
                status=QueueTicket.Status.WAITING,
            )
            .select_related('visit__patient')
            .order_by('-priority', 'created_at', 'id')
        )

        called_tickets = (
            QueueTicket.objects
            .filter(
                department=department,
                status=QueueTicket.Status.CALLED,
            )
            .select_related('visit__patient')
            .order_by('created_at')
        )

        in_service_tickets = (
            QueueTicket.objects
            .filter(
                department=department,
                status=QueueTicket.Status.IN_SERVICE,
            )
            .select_related('visit__patient')
            .order_by('created_at')
        )

    can_change_priority = (
        department is not None
        and department.code == 'TRIAGE'
        and request.user.role in ['NURSE', 'DOCTOR']
        and request.user.assigned_department_id == department.pk
    )

    user_role = request.user.role
    is_opd = department is not None and department.code == 'OPD'

    can_call_next = (
        user_role in ['RECEPTIONIST', 'QUEUE_MANAGER']
        or (user_role == 'DOCTOR' and is_opd)
    )

    # OPD tickets are completed from the consultation page, by a doctor.
    can_open_consultation = is_opd and user_role == 'DOCTOR'

    # Triage tickets are completed by saving the assessment.
    is_triage = department is not None and department.code == 'TRIAGE'
    can_assess = is_triage and user_role in ['NURSE', 'DOCTOR']
    can_complete_service = not (is_opd or is_triage) and user_role in [
        'NURSE', 'DOCTOR', 'LABORATORY', 'PHARMACIST',
    ]

    can_undo_priority = (
        department is not None
        and request.user.role in ['ADMIN', 'QUEUE_MANAGER']
        and (
            request.user.role == 'ADMIN'
            or request.user.assigned_department_id == department.pk
        )
    )

    return render(
        request,
        'queues/dashboard.html',
        {
            'departments': departments,
            'selected_department': department,
            'waiting_tickets': waiting_tickets,
            'called_tickets': called_tickets,
            'in_service_tickets': in_service_tickets,
            'can_change_priority': can_change_priority,
            'can_undo_priority': can_undo_priority,
            'latest_undo_action': (
                get_undoable_actions(department).first()
                if can_undo_priority else None
            ),
            'can_call_next': can_call_next,
            'can_cancel': user_role in CANCEL_ROLES,
            'can_cancel_in_service': user_role in CANCEL_IN_SERVICE_ROLES,
            'can_open_consultation': can_open_consultation,
            'can_assess': can_assess,
            'can_complete_service': can_complete_service,
        },
    )


@login_required
@require_POST
def call_next(request):
    department_id = request.POST.get('department_id', '')

    if not department_id.isdecimal():
        messages.error(request, 'Please select a department.')
        return queue_redirect(None)

    try:
        ticket = call_next_ticket(
            department_id=department_id,
            actor=request.user,
            submission_key=request.POST.get('submission_key'),
        )

        messages.success(
            request,
            f'Patient ticket {ticket.ticket_number} has been called.',
        )

    except NoWaitingTickets:
        messages.warning(
            request,
            'There are no waiting patients in this department.',
        )

    except RepeatedSubmission as error:
        messages.warning(request, str(error))

    except (PermissionError, ValueError) as error:
        messages.error(request, str(error))

    return queue_redirect(department_id)


@login_required
@require_POST
def start_patient_service(request, ticket_id):
    department_id = request.POST.get('department_id')

    try:
        ticket = start_service(
            ticket_id=ticket_id,
            actor=request.user,
        )

        messages.success(
            request,
            f'Service started for ticket {ticket.ticket_number}.',
        )

    except (PermissionError, ValueError) as error:
        messages.error(request, str(error))

    except QueueTicket.DoesNotExist:
        messages.error(request, 'The requested ticket does not exist.')

    return queue_redirect(department_id)


@login_required
@require_POST
def cancel_patient_ticket(request, ticket_id):
    department_id = request.POST.get('department_id')

    try:
        require_confirmation(request.POST)
        ticket = cancel_ticket(
            ticket_id=ticket_id,
            reason=request.POST.get('reason', ''),
            actor=request.user,
        )

        messages.success(
            request,
            f'Ticket {ticket.ticket_number} has been cancelled.',
        )

    except (PermissionError, ValueError) as error:
        messages.error(request, str(error))

    return queue_redirect(department_id)


@login_required
@require_POST
def complete_patient_service(request, ticket_id):
    department_id = request.POST.get('department_id')

    try:
        ticket = complete_service(
            ticket_id=ticket_id,
            actor=request.user,
        )

        messages.success(
            request,
            f'Service completed for ticket {ticket.ticket_number}.',
        )

    except (PermissionError, ValueError) as error:
        messages.error(request, str(error))

    except QueueTicket.DoesNotExist:
        messages.error(request, 'The requested ticket does not exist.')

    return queue_redirect(department_id)


@login_required
@require_POST
def change_priority(request, ticket_id):
    """Change the clinical priority of a waiting patient."""

    department_id = request.POST.get('department_id')
    new_priority = request.POST.get('priority')
    justification = request.POST.get('justification', '').strip()

    try:
        ticket = change_ticket_priority(
            ticket_id=ticket_id,
            new_priority=new_priority,
            actor=request.user,
            justification=justification,
            seen_priority=request.POST.get('seen_priority'),
        )

        messages.success(
            request,
            f'Priority updated for ticket {ticket.ticket_number}.',
        )

    except (PermissionError, ValueError) as error:
        messages.error(request, str(error))

    except QueueTicket.DoesNotExist:
        messages.error(request, 'The requested ticket does not exist.')

    return queue_redirect(department_id)


@login_required
@require_POST
def undo_priority(request):
    """Undo the latest eligible priority change using LIFO."""

    department_id = request.POST.get('department_id', '')

    if not department_id.isdecimal():
        messages.error(request, 'Please select a department.')
        return queue_redirect(None)

    try:
        ticket = undo_latest_priority_change(
            department_id=department_id,
            actor=request.user,
            seen_action=request.POST.get('seen_action'),
        )

        messages.success(
            request,
            (
                f'Priority change for ticket {ticket.ticket_number} '
                f'was undone. Restored priority: '
                f'{ticket.get_priority_display()}.'
            ),
        )

    except (PermissionError, ValueError) as error:
        messages.error(request, str(error))

    except QueueTicket.DoesNotExist:
        messages.error(request, 'The requested ticket does not exist.')

    return queue_redirect(department_id)
