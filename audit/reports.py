"""
Hospital reports, calculated by the database from stored records.

Every report is a function that takes a Period and returns Sections.
Figures headed "now" describe the present; all others cover the period.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.db.models import (
    Avg,
    Case,
    CharField,
    Count,
    DurationField,
    ExpressionWrapper,
    F,
    Max,
    Q,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Lower, TruncDate, TruncMonth
from django.utils import timezone
from django.utils.formats import date_format

from billing.models import Bill, BillItem, Payment, ServicePrice
from clinical.models import Consultation, TriageAssessment
from emergency.models import EmergencyCase
from laboratory.models import LabRequest
from patients.models import Patient, Visit, VisitClosure
from pharmacy.models import DispensingRecord, Prescription, PrescriptionItem
from queues.models import Department, QueueTicket


ROWS_ON_SCREEN = 100

ACTIVE_VISITS = [Visit.Status.OPEN, Visit.Status.IN_PROGRESS]
ACTIVE_TICKETS = [
    QueueTicket.Status.WAITING,
    QueueTicket.Status.CALLED,
    QueueTicket.Status.IN_SERVICE,
]
ZERO = Decimal('0.00')


class Period:
    """Whole local days, from the first to the last, both included."""

    def __init__(self, first, last):
        self.first = first
        self.last = last
        self.start = timezone.make_aware(datetime.combine(first, time.min))
        self.end = timezone.make_aware(
            datetime.combine(last + timedelta(days=1), time.min)
        )

    def filter(self, field):
        return Q(**{f'{field}__gte': self.start, f'{field}__lt': self.end})


@dataclass
class Section:
    """One table. rows is a list, or a queryset for long listings."""

    key: str
    title: str
    columns: list
    rows: object
    note: str = ''

    def count(self):
        if isinstance(self.rows, list):
            return len(self.rows)

        return self.rows.count()

    def shown(self):
        return [
            [display(value) for value in row]
            for row in self.rows[:ROWS_ON_SCREEN]
        ]

    def exported(self):
        yield self.columns

        rows = (
            self.rows if isinstance(self.rows, list)
            else self.rows.iterator(chunk_size=1000)
        )

        for row in rows:
            yield [export(value) for value in row]


# ============================================================
# FORMATTING
# ============================================================

def format_duration(value):
    if value is None:
        return 'No data'

    minutes = round(value.total_seconds() / 60)
    hours, minutes = divmod(minutes, 60)

    return f'{hours} h {minutes:02d} min' if hours else f'{minutes} min'


def display(value):
    """Text shown on screen."""

    if value is None or value == '':
        return '-'

    if isinstance(value, Decimal):
        return f'KES {value:,.2f}'

    if isinstance(value, datetime):
        return date_format(timezone.localtime(value), 'd M Y, H:i')

    if isinstance(value, date):
        return date_format(value, 'd M Y')

    if isinstance(value, timedelta):
        return format_duration(value)

    return str(value)


def export(value):
    """Text written to CSV, easy for a spreadsheet to read."""

    if value is None:
        return ''

    if isinstance(value, Decimal):
        return f'{value:.2f}'

    if isinstance(value, datetime):
        return timezone.localtime(value).strftime('%Y-%m-%d %H:%M')

    if isinstance(value, timedelta):
        return format_duration(value)

    value = str(value)

    # Typed text must not run as a formula when opened in Excel.
    if value.startswith(('=', '+', '-', '@', '\t', '\r')):
        return "'" + value

    return value


def worded(field, choices):
    """The label of a stored code, for listings read from the database."""

    return Case(
        *[When(**{field: value}, then=Value(label))
          for value, label in choices],
        default=F(field),
        output_field=CharField(),
    )


def by_choice(queryset, field, choices):
    """Count rows for every choice, including those with none."""

    counts = dict(
        queryset.order_by().values_list(field).annotate(Count('pk'))
    )

    return [(label, counts.get(value, 0)) for value, label in choices]


def by_day(queryset, field, **values):
    """One row for each day that has records, oldest first."""

    return list(
        queryset.order_by()
        .annotate(day=TruncDate(field))
        .values('day')
        .annotate(**values)
        .order_by('day')
        .values_list('day', *values)
    )


def total(queryset, field):
    return queryset.aggregate(total=Sum(field))['total'] or ZERO


# ============================================================
# QUEUE TIMES, SHARED WITH THE DASHBOARDS
# ============================================================

def elapsed(start, end):
    return ExpressionWrapper(
        F(end) - F(start), output_field=DurationField()
    )


# Waiting: joining the queue until called. Service: start until finish.
WAITING_TIME = elapsed('created_at', 'called_at')
SERVICE_TIME = elapsed('started_at', 'completed_at')


def get_queue_times(tickets):
    return tickets.aggregate(
        waiting=Avg(WAITING_TIME), service=Avg(SERVICE_TIME),
    )


# ============================================================
# REPORTS
# ============================================================

def patient_report(period):
    visits = Visit.objects.filter(period.filter('visit_date'))
    registered = Patient.objects.filter(period.filter('created_at'))

    return [
        Section('summary', 'Patient Summary', ['Measure', 'Number'], [
            ('Total registered patients now', Patient.objects.count()),
            ('New registrations', registered.count()),
            (
                'Patients seen (with a visit)',
                visits.aggregate(
                    n=Count('patient', distinct=True),
                )['n'],
            ),
        ]),
        Section(
            'registrations', 'New Registrations by Date',
            ['Date', 'Patients'],
            by_day(registered, 'created_at', count=Count('pk')),
        ),
        Section(
            'visits', 'Patient Visit History',
            ['Patient Number', 'Visit Number', 'Visit Date', 'Status',
             'Completed'],
            visits.order_by('-visit_date', 'pk').values_list(
                'patient__patient_number', 'visit_number', 'visit_date',
                worded('status', Visit.Status.choices), 'completed_at',
            ),
        ),
    ]


def visit_report(period):
    visits = Visit.objects.filter(period.filter('visit_date'))
    active = Count('pk', filter=Q(status__in=ACTIVE_VISITS))
    completed = Count('pk', filter=Q(status=Visit.Status.COMPLETED))
    cancelled = Count('pk', filter=Q(status=Visit.Status.CANCELLED))
    totals = visits.aggregate(
        total=Count('pk'),
        active=active, completed=completed, cancelled=cancelled,
    )

    departments = list(
        Department.objects.annotate(visits=Count(
            'tickets__visit',
            distinct=True,
            filter=period.filter('tickets__visit__visit_date'),
        )).order_by('name').values_list('name', 'visits')
    )
    departments.append((
        'Emergency',
        EmergencyCase.objects.filter(
            period.filter('visit__visit_date')
        ).count(),
    ))

    return [
        Section('summary', 'Visit Summary', ['Measure', 'Number'], [
            ('Total visits', totals['total']),
            ('Completed visits', totals['completed']),
            ('Cancelled visits', totals['cancelled']),
            ('Active visits', totals['active']),
            (
                'All active visits now',
                Visit.objects.filter(status__in=ACTIVE_VISITS).count(),
            ),
        ]),
        Section(
            'departments', 'Visits by Department',
            ['Department', 'Visits'], departments,
            'A visit is counted once in every department it passed through.',
        ),
        Section(
            'dates', 'Visits by Date',
            ['Date', 'Total', 'Completed', 'Cancelled', 'Active'],
            by_day(
                visits, 'visit_date', total=Count('pk'),
                completed=completed, cancelled=cancelled, active=active,
            ),
        ),
        Section(
            'closures', 'Visits Closed by Administrators',
            ['Closed', 'Visit Number', 'Closed By', 'Previous Status',
             'New Status', 'Reason'],
            VisitClosure.objects.filter(
                period.filter('closed_at'),
            ).values_list(
                'closed_at', 'visit__visit_number', 'closed_by__username',
                worded('previous_status', Visit.Status.choices),
                worded('new_status', Visit.Status.choices),
                'reason',
            ),
            'Listed by the date of closing, not the date of the visit.',
        ),
    ]


def queue_report(period):
    tickets = QueueTicket.objects.filter(period.filter('created_at'))
    totals = tickets.aggregate(
        total=Count('pk'),
        completed=Count('pk', filter=Q(
            status=QueueTicket.Status.COMPLETED)),
        cancelled=Count('pk', filter=Q(
            status=QueueTicket.Status.CANCELLED)),
    )
    times = get_queue_times(tickets)
    joined = period.filter('tickets__created_at')

    def count(*statuses):
        return Count(
            'tickets', filter=joined & Q(tickets__status__in=statuses)
        )

    return [
        Section('summary', 'Queue Summary', ['Measure', 'Value'], [
            (
                'Patients waiting now',
                QueueTicket.objects.filter(
                    status=QueueTicket.Status.WAITING,
                ).count(),
            ),
            ('Tickets issued', totals['total']),
            ('Completed tickets', totals['completed']),
            ('Cancelled tickets', totals['cancelled']),
            ('Average waiting time', format_duration(times['waiting'])),
            ('Average service time', format_duration(times['service'])),
        ], 'Waiting time runs from joining the queue until being called. '
           'Service time runs from the start of service until completion.'),
        Section(
            'departments', 'Department Performance',
            ['Department', 'Tickets', 'Completed', 'Cancelled',
             'Still Active', 'Average Waiting', 'Average Service'],
            [
                (*row[:5], format_duration(row[5]), format_duration(row[6]))
                for row in Department.objects.annotate(
                    issued=Count('tickets', filter=joined),
                    completed=count(QueueTicket.Status.COMPLETED),
                    cancelled=count(QueueTicket.Status.CANCELLED),
                    active=count(*ACTIVE_TICKETS),
                    waiting=Avg(
                        elapsed('tickets__created_at', 'tickets__called_at'),
                        filter=joined,
                    ),
                    service=Avg(
                        elapsed(
                            'tickets__started_at', 'tickets__completed_at',
                        ),
                        filter=joined,
                    ),
                ).order_by('name').values_list(
                    'name', 'issued', 'completed', 'cancelled', 'active',
                    'waiting', 'service',
                )
            ],
        ),
    ]


def clinical_report(period):
    triage = TriageAssessment.objects.filter(
        period.filter('completed_at'), is_completed=True,
    )
    consultations = Consultation.objects.filter(
        period.filter('consulted_at')
    )
    cases = EmergencyCase.objects.filter(period.filter('created_at'))
    consultation_totals = consultations.aggregate(
        total=Count('pk'),
        completed=Count('pk', filter=Q(
            visit__status=Visit.Status.COMPLETED)),
        patients=Count('visit__patient', distinct=True),
    )

    return [
        Section(
            'priorities', 'Triage Priority Distribution',
            ['Priority', 'Assessments'],
            by_choice(triage, 'priority', QueueTicket.Priority.choices),
        ),
        Section(
            'consultations', 'Consultations', ['Measure', 'Number'], [
                ('Consultations', consultation_totals['total']),
                (
                    'Consultations with the visit completed',
                    consultation_totals['completed'],
                ),
                ('Patients seen', consultation_totals['patients']),
            ],
        ),
        Section(
            'doctors', 'Consultations by Doctor',
            ['Doctor', 'Consultations'],
            [
                (
                    f'{first} {last}'.strip() if first or last
                    else username or 'Unknown staff member',
                    count,
                )
                for first, last, username, count in
                consultations.order_by().values_list(
                    'doctor__first_name', 'doctor__last_name',
                    'doctor__username',
                ).annotate(n=Count('pk')).order_by('-n', 'doctor__username')
            ],
        ),
        Section(
            'emergencies', 'Emergency Cases', ['Measure', 'Value'], [
                ('Cases registered', cases.count()),
                *by_choice(cases, 'status', EmergencyCase.Status.choices),
                (
                    'Average time to treatment',
                    format_duration(cases.aggregate(t=Avg(elapsed(
                        'created_at', 'treatment_started_at',
                    )))['t']),
                ),
                ('All open cases now', EmergencyCase.objects.open().count()),
            ],
        ),
        Section(
            'outcomes', 'Emergency Outcomes', ['Outcome', 'Cases'],
            by_choice(cases.filter(
                status=EmergencyCase.Status.CLOSED,
            ), 'outcome', EmergencyCase.Outcome.choices),
        ),
    ]


def laboratory_report(period):
    requests = LabRequest.objects.filter(period.filter('requested_at'))
    requested = dict(by_day(requests, 'requested_at', n=Count('pk')))
    completed = dict(by_day(
        LabRequest.objects.filter(
            period.filter('completed_at'),
            status=LabRequest.Status.COMPLETED,
        ),
        'completed_at', n=Count('pk'),
    ))

    return [
        Section('summary', 'Laboratory Summary', ['Measure', 'Value'], [
            ('Tests requested', requests.count()),
            *by_choice(requests, 'status', LabRequest.Status.choices),
            (
                'Average time from request to result',
                format_duration(requests.aggregate(t=Avg(elapsed(
                    'requested_at', 'completed_at',
                )))['t']),
            ),
            (
                'All results outstanding now',
                LabRequest.objects.filter(status__in=[
                    LabRequest.Status.PENDING,
                    LabRequest.Status.IN_PROGRESS,
                ]).count(),
            ),
        ]),
        Section(
            'dates', 'Test Volumes by Date',
            ['Date', 'Requested', 'Completed'],
            [
                (day, requested.get(day, 0), completed.get(day, 0))
                for day in sorted(requested.keys() | completed.keys())
            ],
        ),
        Section(
            'tests', 'Requests by Test', ['Test', 'Requests'],
            # Spelling differs between doctors; only case is ignored.
            list(
                requests.order_by().annotate(test=Lower('test_name'))
                .values('test').annotate(n=Count('pk'))
                .order_by('-n', 'test')
                .annotate(name=Max('test_name')).values_list('name', 'n')
            ),
        ),
    ]


def pharmacy_report(period):
    prescriptions = Prescription.objects.filter(
        period.filter('prescribed_at')
    )
    dispensed = DispensingRecord.objects.filter(
        period.filter('dispensed_at')
    )
    handed_over = dispensed.aggregate(n=Count('pk'), units=Sum('quantity'))
    outstanding = PrescriptionItem.objects.filter(
        prescription__status__in=[
            Prescription.Status.PENDING, Prescription.Status.PARTIAL,
        ],
        quantity_dispensed__lt=F('quantity_prescribed'),
    )

    def waiting(status):
        return Prescription.objects.filter(status=status).count()

    return [
        Section('summary', 'Pharmacy Summary', ['Measure', 'Number'], [
            ('Prescriptions issued', prescriptions.count()),
            *by_choice(prescriptions, 'status', Prescription.Status.choices),
            ('Times medicine was handed over', handed_over['n']),
            ('Units dispensed', handed_over['units'] or 0),
        ]),
        Section(
            'outstanding', 'Waiting to Be Dispensed Now',
            ['Measure', 'Number'], [
                (
                    'Pending prescriptions',
                    waiting(Prescription.Status.PENDING),
                ),
                (
                    'Partially dispensed prescriptions',
                    waiting(Prescription.Status.PARTIAL),
                ),
                (
                    'Units still to dispense',
                    outstanding.aggregate(units=Sum(
                        F('quantity_prescribed') - F('quantity_dispensed')
                    ))['units'] or 0,
                ),
            ],
        ),
        Section(
            'medicines', 'Medicines Dispensed',
            ['Medicine', 'Dosage', 'Times Dispensed', 'Units'],
            list(
                dispensed.order_by().annotate(
                    medicine_key=Lower('item__medicine'),
                    dosage_key=Lower('item__dosage'),
                ).values('medicine_key', 'dosage_key').annotate(
                    medicine=Max('item__medicine'),
                    dosage=Max('item__dosage'),
                    times=Count('pk'), units=Sum('quantity'),
                ).order_by('-units', 'medicine_key', 'dosage_key')
                .values_list('medicine', 'dosage', 'times', 'units')
            ),
        ),
    ]


def financial_report(period):
    charges = BillItem.objects.filter(period.filter('added_at'))
    payments = Payment.objects.filter(period.filter('paid_at'))
    all_bills = Bill.objects.aggregate(
        charged=Sum('total_charges'), paid=Sum('total_paid'),
    )
    categories = dict(ServicePrice.Category.choices)
    methods = {
        method: (count, amount)
        for method, count, amount in payments.order_by()
        .values_list('method').annotate(Count('pk'), Sum('amount'))
    }

    return [
        Section('summary', 'Financial Summary', ['Measure', 'Amount'], [
            ('Total billed', total(charges, 'amount')),
            ('Total payments received', total(payments, 'amount')),
            (
                'All outstanding balances now',
                (all_bills['charged'] or ZERO) - (all_bills['paid'] or ZERO),
            ),
        ], 'Payments in a period may be for charges made earlier.'),
        Section(
            'methods', 'Payments by Method',
            ['Method', 'Payments', 'Amount'],
            [
                (label, *methods.get(value, (0, ZERO)))
                for value, label in Payment.Method.choices
            ],
        ),
        Section(
            'categories', 'Charges by Category',
            ['Category', 'Charges', 'Amount'],
            [
                # Charges without a catalogue service are medicines.
                (categories.get(category, 'Medicines'), count, amount)
                for category, count, amount in charges.order_by()
                .values_list('service__category')
                .annotate(Count('pk'), Sum('amount'))
                .order_by(F('service__category').asc(nulls_last=True))
            ],
        ),
        Section(
            'daily', 'Daily Collections', ['Date', 'Payments', 'Amount'],
            by_day(
                payments, 'paid_at', count=Count('pk'), sum=Sum('amount'),
            ),
        ),
        Section(
            'monthly', 'Monthly Collections',
            ['Month', 'Payments', 'Amount'],
            [
                (date_format(month, 'F Y'), count, amount)
                for month, count, amount in payments.order_by()
                .annotate(month=TruncMonth('paid_at')).values_list('month')
                .annotate(Count('pk'), Sum('amount')).order_by('month')
            ],
            'Only payments inside the chosen dates are counted.',
        ),
    ]


REPORTS = {
    'patients': ('Patients', patient_report),
    'visits': ('Visits', visit_report),
    'queues': ('Queues', queue_report),
    'clinical': ('Clinical', clinical_report),
    'laboratory': ('Laboratory', laboratory_report),
    'pharmacy': ('Pharmacy', pharmacy_report),
    'financial': ('Financial', financial_report),
}
