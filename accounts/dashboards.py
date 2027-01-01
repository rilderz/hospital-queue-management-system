"""The figures and worklists shown on each role's home page."""

from django.db.models import Count, Exists, OuterRef, Q, Subquery, Sum
from django.urls import reverse
from django.utils import timezone

from audit.reports import (
    ACTIVE_TICKETS,
    ACTIVE_VISITS,
    display,
    format_duration,
    get_queue_times,
)
from billing.models import Bill, Payment
from clinical.models import Consultation, TriageAssessment
from emergency.models import EmergencyCase
from laboratory.models import LabRequest
from patients.models import Patient, Visit
from pharmacy.models import DispensingRecord, Prescription
from queues.delays import delayed
from queues.models import Department, QueueTicket

from .models import User


ROWS = 8
Ticket = QueueTicket.Status
Lab = LabRequest.Status
Rx = Prescription.Status


# ============================================================
# BUILDING BLOCKS
# ============================================================

def stat(label, value, url=None):
    return {'label': label, 'value': display(value), 'url': url}


def table(title, columns, queryset, cells, link=None, more=None):
    """The first few records. link(record) is where "Open" leads."""

    records = list(queryset[:ROWS + 1])

    return {
        'title': title,
        'columns': columns,
        'rows': [
            {
                'cells': [display(cell) for cell in cells(record)],
                'url': link(record) if link else None,
            }
            for record in records[:ROWS]
        ],
        'has_links': link is not None,
        'has_more': len(records) > ROWS,
        'limit': ROWS,
        'more': more,
    }


def name(patient):
    return f'{patient.first_name} {patient.last_name}'


def today(field):
    return Q(**{f'{field}__date': timezone.localdate()})


def count_statuses(queryset, *statuses, field='status'):
    """Count several statuses with one query."""

    counts = dict(
        queryset.order_by().values_list(field).annotate(Count('pk'))
    )

    return [counts.get(status, 0) for status in statuses]


def with_emergency_flag(queryset):
    """Mark records whose visit is an open emergency, listed first."""

    return queryset.annotate(is_emergency=Exists(
        EmergencyCase.objects.open().filter(visit_id=OuterRef('visit_id'))
    )).select_related('visit__patient')


def flag(record):
    return 'Emergency' if record.is_emergency else 'Routine'


def tickets_in(department):
    return QueueTicket.objects.filter(
        department=department,
    ).select_related('visit__patient', 'department')


def department_table(title):
    """Live counts for every active department. Names no patients."""

    def count(status, extra=Q()):
        return Count('tickets', filter=Q(tickets__status=status) & extra)

    return table(
        title,
        ['Department', 'Waiting', 'Called', 'In Service',
         'Delayed', 'Completed Today'],
        Department.objects.filter(is_active=True).annotate(
            waiting=count(Ticket.WAITING),
            called=count(Ticket.CALLED),
            serving=count(Ticket.IN_SERVICE),
            late=Count('tickets', filter=delayed('tickets__')),
            done=count(Ticket.COMPLETED, today('tickets__completed_at')),
        ).order_by('name'),
        lambda d: [
            d.name, d.waiting, d.called, d.serving, d.late, d.done,
        ],
    )


def emergency_table():
    return table(
        'Emergency Cases Requiring Attention',
        ['Case', 'Patient', 'Problem', 'Status', 'Registered'],
        EmergencyCase.objects.open().select_related('visit__patient'),
        lambda c: [
            c.case_number, name(c.patient), c.presenting_problem[:80],
            c.get_status_display(), c.created_at,
        ],
        link=lambda c: reverse('emergency:detail', args=[c.pk]),
        more=reverse('emergency:dashboard'),
    )


# ============================================================
# ONE FUNCTION FOR EACH ROLE
# ============================================================

def admin(user):
    visits = Visit.objects.aggregate(
        total=Count('pk'),
        active=Count('pk', filter=Q(status__in=ACTIVE_VISITS)),
        completed=Count('pk', filter=Q(status=Visit.Status.COMPLETED)),
    )
    bills = Bill.objects.aggregate(
        count=Count('pk'),
        charged=Sum('total_charges', default=0),
        paid=Sum('total_paid', default=0),
    )
    visit_report = reverse('reports:report', args=['visits'])
    roles = dict(User.Role.choices)

    return [
        stat('Registered Patients', Patient.objects.count(),
             reverse('patient_list')),
        stat('Total Visits', visits['total'], visit_report),
        stat('Active Visits', visits['active'], visit_report),
        stat('Completed Visits', visits['completed'], visit_report),
        stat('Emergency Cases', EmergencyCase.objects.count(),
             reverse('emergency:dashboard')),
        stat('Active Queue Tickets', QueueTicket.objects.filter(
            status__in=ACTIVE_TICKETS,
        ).count(), reverse('queues:dashboard')),
        stat('Laboratory Requests', LabRequest.objects.count(),
             reverse('laboratory:dashboard')),
        stat('Prescriptions', Prescription.objects.count(),
             reverse('pharmacy:dashboard')),
        stat('Total Bills', bills['count'], reverse('billing:bill_list')),
        stat('Payments Received', f"KES {bills['paid']:,.2f}",
             reverse('billing:payment_list')),
        stat('Outstanding Balances',
             f"KES {bills['charged'] - bills['paid']:,.2f}",
             reverse('billing:summary')),
        stat('Active Staff', User.objects.filter(is_active=True).count()),
    ], [
        department_table('Department Queues'),
        table(
            'Open Visits Without a Queue Ticket',
            ['Visit', 'Patient', 'Registered'],
            Visit.objects.filter(
                ~Exists(QueueTicket.objects.filter(
                    visit=OuterRef('pk'), status__in=ACTIVE_TICKETS)),
                ~Exists(EmergencyCase.objects.open().filter(
                    visit=OuterRef('pk'))),
                status=Visit.Status.OPEN,
            ).select_related('patient').order_by('visit_date'),
            lambda v: [v.visit_number, name(v.patient), v.visit_date],
            link=lambda v: reverse(
                'visit_detail', args=[v.patient_id, v.pk]),
        ),
        table(
            'Staff Accounts by Role', ['Role', 'Active', 'Inactive'],
            User.objects.order_by().values('role').annotate(
                active=Count('pk', filter=Q(is_active=True)),
                inactive=Count('pk', filter=Q(is_active=False)),
            ).order_by('role'),
            lambda row: [
                roles.get(row['role'], row['role']),
                row['active'], row['inactive'],
            ],
        ) | {'has_more': False},
    ]


def receptionist(user):
    active = Visit.objects.filter(
        status__in=ACTIVE_VISITS,
    ).select_related('patient')
    waiting = QueueTicket.objects.filter(
        status=Ticket.WAITING,
    ).select_related('visit__patient', 'department')
    current = QueueTicket.objects.filter(
        visit=OuterRef('pk'), status__in=ACTIVE_TICKETS,
    )

    return [
        stat('Active Visits', active.count()),
        stat('Waiting Patients', waiting.count()),
        stat('Visits Registered Today', Visit.objects.filter(
            today('visit_date')).count()),
        stat('New Patients Today', Patient.objects.filter(
            today('created_at')).count(), reverse('patient_list')),
    ], [
        table(
            'Active Visits',
            ['Visit', 'Patient', 'Registered', 'Current Queue'],
            active.annotate(queue=Subquery(
                current.values('department__name')[:1]
            )).order_by('-visit_date'),
            lambda v: [
                v.visit_number, name(v.patient), v.visit_date,
                v.queue or 'Not in a queue',
            ],
            link=lambda v: reverse('patient_detail', args=[v.patient_id]),
        ),
        table(
            'Waiting Patients',
            ['Ticket', 'Patient', 'Department', 'Waiting Since'],
            waiting.order_by('created_at'),
            lambda t: [
                t.ticket_number, name(t.visit.patient), t.department.name,
                t.created_at,
            ],
            link=lambda t: reverse(
                'patient_detail', args=[t.visit.patient_id]),
        ),
        department_table('Current Queues'),
    ]


def nurse(user):
    in_triage = bool(
        user.assigned_department and user.assigned_department.code == 'TRIAGE'
    )
    worklist = reverse('clinical:triage_dashboard') if in_triage else None
    tickets = QueueTicket.objects.filter(
        department__code='TRIAGE',
    ).select_related('visit__patient')
    waiting, called, assessing = count_statuses(
        tickets, Ticket.WAITING, Ticket.CALLED, Ticket.IN_SERVICE,
    )
    done = TriageAssessment.objects.filter(
        today('completed_at'), is_completed=True,
    ).select_related('visit__patient')
    priorities = dict(QueueTicket.Priority.choices)

    def rows(title, queryset, link):
        return table(
            title,
            ['Ticket', 'Patient', 'Priority', 'Status', 'Arrived'],
            queryset.order_by('-priority', 'created_at', 'id'),
            lambda t: [
                t.ticket_number, name(t.visit.patient),
                t.get_priority_display(), t.get_status_display(),
                t.created_at,
            ],
            link=link if in_triage else None,
            more=worklist,
        )

    return [
        stat('Awaiting Assessment', waiting + called, worklist),
        stat('Delayed Patients', tickets.filter(delayed()).count(),
             worklist),
        stat('Being Assessed', assessing, worklist),
        stat('Assessments Completed Today', done.count()),
        stat('Open Emergencies', EmergencyCase.objects.open().count(),
             reverse('emergency:dashboard')),
    ], [
        rows(
            'Patients Being Assessed',
            tickets.filter(status=Ticket.IN_SERVICE),
            lambda t: reverse('clinical:triage_assessment', args=[t.pk]),
        ),
        rows(
            'Patients Awaiting Assessment',
            tickets.filter(status__in=[Ticket.WAITING, Ticket.CALLED]),
            lambda t: worklist,
        ),
        table(
            'Priorities Given Today', ['Priority', 'Patients'],
            done.order_by().values('priority').annotate(
                n=Count('pk')).order_by('-priority'),
            lambda row: [priorities[row['priority']], row['n']],
        ),
        table(
            'Completed Assessments Today',
            ['Patient', 'Complaint', 'Priority', 'Reason for Priority',
             'Completed'],
            done.order_by('-completed_at'),
            lambda a: [
                name(a.visit.patient), a.chief_complaint[:80],
                a.get_priority_display(), a.priority_justification[:80],
                a.completed_at,
            ],
            link=lambda a: reverse(
                'patient_history', args=[a.visit.patient_id]),
        ),
        emergency_table(),
    ]


def doctor(user):
    stats, tables = [], []
    department = user.assigned_department

    # Outpatient lists belong to doctors who work in that department.
    if department and department.code == 'OPD':
        tickets = tickets_in(department)
        waiting, called, serving = count_statuses(
            tickets, Ticket.WAITING, Ticket.CALLED, Ticket.IN_SERVICE,
        )
        page = reverse('clinical:consultation_dashboard')
        stats += [
            stat('Awaiting Consultation', waiting + called, page),
            stat('Delayed Patients', tickets.filter(delayed()).count(),
                 page),
            stat('Under Consultation', serving, page),
        ]
        columns = ['Ticket', 'Patient', 'Priority', 'Status', 'Arrived']

        def cells(ticket):
            return [
                ticket.ticket_number, name(ticket.visit.patient),
                ticket.get_priority_display(), ticket.get_status_display(),
                ticket.created_at,
            ]

        tables += [
            table(
                'Patients Under Consultation', columns,
                tickets.filter(status=Ticket.IN_SERVICE), cells,
                link=lambda t: reverse(
                    'clinical:consultation', args=[t.pk]),
                more=page,
            ),
            table(
                'Patients Awaiting Consultation', columns,
                tickets.filter(status__in=[Ticket.WAITING, Ticket.CALLED])
                .order_by('-priority', 'created_at', 'id'),
                cells, link=lambda t: page, more=page,
            ),
        ]

    requests = LabRequest.objects.filter(
        requested_by=user).select_related('visit__patient')
    prescriptions = Prescription.objects.filter(
        prescribed_by=user).select_related('visit__patient')
    outstanding = requests.filter(
        status__in=[Lab.PENDING, Lab.IN_PROGRESS])

    stats += [
        stat('Open Emergencies', EmergencyCase.objects.open().count(),
             reverse('emergency:dashboard')),
        stat('My Lab Results Outstanding', outstanding.count(),
             reverse('laboratory:my_requests')),
        stat('My Prescriptions Not Fully Dispensed', prescriptions.filter(
            status__in=[Rx.PENDING, Rx.PARTIAL]).count()),
    ]
    tables += [
        emergency_table(),
        table(
            'My Latest Laboratory Results',
            ['Patient', 'Test', 'Result', 'Completed'],
            requests.filter(status=Lab.COMPLETED).order_by('-completed_at'),
            lambda r: [
                name(r.visit.patient), r.test_name, r.result[:80],
                r.completed_at,
            ],
            link=lambda r: reverse('laboratory:detail', args=[r.pk]),
            more=reverse('laboratory:my_requests'),
        ),
        table(
            'My Recent Prescriptions',
            ['Prescription', 'Patient', 'Status', 'Units Dispensed'],
            prescriptions.annotate(
                given=Sum('items__quantity_dispensed', default=0),
                total=Sum('items__quantity_prescribed', default=0),
            ).order_by('-prescribed_at'),
            lambda p: [
                p.prescription_number, name(p.visit.patient),
                p.get_status_display(), f'{p.given} of {p.total}',
            ],
            link=lambda p: reverse('pharmacy:detail', args=[p.pk]),
        ),
        table(
            'My Recent Consultations',
            ['Patient', 'Visit', 'Diagnosis', 'Date'],
            Consultation.objects.filter(doctor=user).select_related(
                'visit__patient').order_by('-consulted_at'),
            lambda c: [
                name(c.visit.patient), c.visit.visit_number,
                c.diagnosis[:80], c.consulted_at,
            ],
            link=lambda c: reverse(
                'patient_history', args=[c.visit.patient_id]),
        ),
    ]

    return stats, tables


def laboratory(user):
    page = reverse('laboratory:dashboard')
    requests = with_emergency_flag(LabRequest.objects.all())
    pending, in_progress, completed = count_statuses(
        LabRequest.objects.all(),
        Lab.PENDING, Lab.IN_PROGRESS, Lab.COMPLETED,
    )
    outstanding = requests.filter(
        status__in=[Lab.PENDING, Lab.IN_PROGRESS])

    def link(record):
        return reverse('laboratory:detail', args=[record.pk])

    def rows(title, queryset):
        return table(
            title, ['Request', 'Patient', 'Test', 'Urgency', 'Requested'],
            queryset,
            lambda r: [
                r.request_number, name(r.visit.patient), r.test_name,
                flag(r), r.requested_at,
            ],
            link=link, more=page,
        )

    return [
        stat('Pending Tests', pending, page),
        stat('Emergency Requests', outstanding.filter(
            is_emergency=True).count(), page),
        stat('Tests in Progress', in_progress, page),
        stat('Results Outstanding', pending + in_progress, page),
        stat('Completed Today', LabRequest.objects.filter(
            today('completed_at')).count(), page),
        stat('Completed Tests', completed),
    ], [
        rows('Emergency Requests', outstanding.filter(
            is_emergency=True).order_by('requested_at')),
        rows('Pending Requests', requests.filter(
            status=Lab.PENDING).order_by('-is_emergency', 'requested_at')),
        rows('Tests in Progress', requests.filter(
            status=Lab.IN_PROGRESS,
        ).order_by('-is_emergency', 'requested_at')),
        table(
            'Recently Completed Tests',
            ['Request', 'Patient', 'Test', 'Completed'],
            requests.filter(status=Lab.COMPLETED).order_by('-completed_at'),
            lambda r: [
                r.request_number, name(r.visit.patient), r.test_name,
                r.completed_at,
            ],
            link=link,
        ),
    ]


def pharmacist(user):
    page = reverse('pharmacy:dashboard')
    prescriptions = with_emergency_flag(Prescription.objects.annotate(
        given=Sum('items__quantity_dispensed', default=0),
        total=Sum('items__quantity_prescribed', default=0),
    ))
    pending, partial, dispensed = count_statuses(
        Prescription.objects.all(), Rx.PENDING, Rx.PARTIAL, Rx.DISPENSED,
    )
    emergencies = prescriptions.filter(
        status__in=[Rx.PENDING, Rx.PARTIAL], is_emergency=True,
    )

    def rows(title, queryset, more=page):
        return table(
            title,
            ['Prescription', 'Patient', 'Urgency', 'Units Dispensed',
             'Prescribed'],
            queryset,
            lambda p: [
                p.prescription_number, name(p.visit.patient), flag(p),
                f'{p.given} of {p.total}', p.prescribed_at,
            ],
            link=lambda p: reverse('pharmacy:detail', args=[p.pk]),
            more=more,
        )

    return [
        stat('Pending Prescriptions', pending, page),
        stat('Emergency Prescriptions', emergencies.count(), page),
        stat('Partially Dispensed', partial, page),
        stat('Fully Dispensed', dispensed),
    ], [
        rows('Emergency Prescriptions',
             emergencies.order_by('prescribed_at')),
        rows('Pending Prescriptions', prescriptions.filter(
            status=Rx.PENDING).order_by('-is_emergency', 'prescribed_at')),
        rows('Partially Dispensed', prescriptions.filter(
            status=Rx.PARTIAL).order_by('-is_emergency', 'prescribed_at')),
        rows('Recently Completed', prescriptions.filter(
            status=Rx.DISPENSED).order_by('-completed_at'), more=None),
        table(
            'Recent Dispensing History',
            ['Medicine', 'Quantity', 'Patient', 'Dispensed By', 'Date'],
            DispensingRecord.objects.select_related(
                'item__prescription__visit__patient', 'dispensed_by'),
            lambda r: [
                r.item, r.quantity,
                name(r.item.prescription.visit.patient),
                r.dispensed_by and (
                    r.dispensed_by.get_full_name()
                    or r.dispensed_by.username
                ),
                r.dispensed_at,
            ],
            link=lambda r: reverse(
                'pharmacy:detail', args=[r.item.prescription_id]),
        ),
    ]


def cashier(user):
    bills = reverse('billing:bill_list')
    payments = reverse('billing:payment_list')
    unpaid, partial, paid = count_statuses(
        Bill.objects.all(), Bill.Status.UNPAID,
        Bill.Status.PARTIALLY_PAID, Bill.Status.PAID,
    )
    totals = Bill.objects.aggregate(
        charged=Sum('total_charges', default=0),
        paid=Sum('total_paid', default=0),
    )
    received_today = Payment.objects.filter(
        today('paid_at')).aggregate(n=Sum('amount', default=0))['n']
    awaiting = Bill.objects.exclude(
        status=Bill.Status.PAID,
    ).filter(total_charges__gt=0).select_related('visit__patient')

    return [
        stat('Unpaid Bills', unpaid, f'{bills}?status=UNPAID'),
        stat('Partially Paid Bills', partial,
             f'{bills}?status=PARTIALLY_PAID'),
        stat('Paid Bills', paid, f'{bills}?status=PAID'),
        stat('Received Today', f'KES {received_today:,.2f}', payments),
        stat('Total Payments Received', f"KES {totals['paid']:,.2f}",
             payments),
        stat('Outstanding Balances',
             f"KES {totals['charged'] - totals['paid']:,.2f}", bills),
    ], [
        table(
            'Bills Awaiting Payment',
            ['Bill', 'Patient', 'Visit', 'Balance'],
            awaiting.order_by('created_at'),
            lambda b: [
                b.bill_number, name(b.patient), b.visit.visit_number,
                b.balance,
            ],
            link=lambda b: reverse('billing:bill_detail', args=[b.pk]),
            more=bills,
        ),
        table(
            'Recent Transactions',
            ['Receipt', 'Patient', 'Method', 'Amount', 'Date'],
            Payment.objects.select_related('bill__visit__patient'),
            lambda p: [
                p.receipt_number, name(p.bill.patient),
                p.get_method_display(), p.amount, p.paid_at,
            ],
            link=lambda p: reverse('billing:receipt', args=[p.pk]),
            more=payments,
        ),
    ]


def queue_manager(user):
    department = user.assigned_department
    departments = department_table('Department Queues')

    # Managers see patients in their own department only.
    if department is None:
        return [], [departments]

    page = reverse('queues:dashboard')
    tickets = tickets_in(department)
    waiting, called, serving = count_statuses(
        tickets, Ticket.WAITING, Ticket.CALLED, Ticket.IN_SERVICE,
    )
    completed = tickets.filter(
        today('completed_at'), status=Ticket.COMPLETED)
    times = get_queue_times(QueueTicket.objects.filter(
        today('created_at'), department=department))

    def rows(title, status):
        return table(
            title, ['Ticket', 'Patient', 'Priority', 'Joined Queue'],
            tickets.filter(status=status).order_by(
                '-priority', 'created_at', 'id'),
            lambda t: [
                t.ticket_number, name(t.visit.patient),
                t.get_priority_display(), t.created_at,
            ],
            more=page,
        )

    return [
        stat('Waiting Patients', waiting, page),
        stat('Called Patients', called, page),
        stat('Delayed Patients', tickets.filter(delayed()).count(), page),
        stat('Receiving Service', serving, page),
        stat('Completed Today', completed.count()),
        stat('Average Waiting Today', format_duration(times['waiting'])),
        stat('Average Service Today', format_duration(times['service'])),
    ], [
        departments,
        rows(f'Waiting in {department.name}', Ticket.WAITING),
        rows(f'Called in {department.name}', Ticket.CALLED),
        rows(f'Receiving Service in {department.name}', Ticket.IN_SERVICE),
        table(
            f'Completed Today in {department.name}',
            ['Ticket', 'Patient', 'Completed'],
            completed.order_by('-completed_at'),
            lambda t: [
                t.ticket_number, name(t.visit.patient), t.completed_at,
            ],
        ),
    ]


def auditor(user):
    received = Payment.objects.aggregate(n=Sum('amount', default=0))['n']

    return [
        stat('Registered Patients', Patient.objects.count(),
             reverse('reports:report', args=['patients'])),
        stat('Total Visits', Visit.objects.count(),
             reverse('reports:report', args=['visits'])),
        stat('Payments Received', f'KES {received:,.2f}',
             reverse('reports:report', args=['financial'])),
    ], [department_table('Department Queues')]


DASHBOARDS = {
    'ADMIN': admin,
    'RECEPTIONIST': receptionist,
    'NURSE': nurse,
    'DOCTOR': doctor,
    'LABORATORY': laboratory,
    'PHARMACIST': pharmacist,
    'CASHIER': cashier,
    'QUEUE_MANAGER': queue_manager,
    'AUDITOR': auditor,
}


def get_dashboard(user):
    """Return the figures and tables for the user's role."""

    build = DASHBOARDS.get(user.role)

    return build(user) if build else ([], [])
