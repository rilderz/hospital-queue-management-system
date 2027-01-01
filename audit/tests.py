from datetime import date, datetime, timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from billing import services as billing
from billing.models import ServicePrice
from clinical.models import Consultation, TriageAssessment
from emergency.models import EmergencyCase, EmergencyCaseEvent
from laboratory.models import LabRequest
from patients.models import Patient, Visit
from pharmacy.models import (
    MedicinePrice,
    Prescription,
    PrescriptionItem,
)
from pharmacy.services import dispense
from queues.models import Department, QueueEvent, QueueTicket

from .forms import PeriodForm
from .reports import REPORTS, Period


ROLES = [
    ('admin', 'ADMIN', None), ('receptionist', 'RECEPTIONIST', 'OPD'),
    ('nurse', 'NURSE', 'TRIAGE'), ('doctor', 'DOCTOR', 'OPD'),
    ('lab', 'LABORATORY', None), ('pharmacist', 'PHARMACIST', None),
    ('cashier', 'CASHIER', None), ('manager', 'QUEUE_MANAGER', 'TRIAGE'),
    ('auditor', 'AUDITOR', None),
    # Staff whose department does not match their usual pages.
    ('spare_nurse', 'NURSE', None), ('spare_doctor', 'DOCTOR', None),
    ('spare_reception', 'RECEPTIONIST', None),
    ('spare_manager', 'QUEUE_MANAGER', None),
]


class IntegrationTests(TestCase):
    """One outpatient and one emergency, seen from every role."""

    @classmethod
    def setUpTestData(cls):
        cls.departments = {
            'TRIAGE': Department.objects.create(
                code='TRIAGE', name='Triage'),
            'OPD': Department.objects.create(
                code='OPD', name='General Outpatient'),
        }
        for username, role, department in ROLES:
            setattr(cls, username, User.objects.create_user(
                username, password='test-pass', role=role,
                assigned_department=cls.departments.get(department)))

        cls.now = timezone.now()
        cls.jane = cls.make_patient('Jane')
        cls.visit = Visit.objects.create(
            patient=cls.jane, status='COMPLETED', completed_at=cls.now,
            reason_for_visit='Fever', registered_by=cls.receptionist)
        ticket = cls.make_ticket(cls.visit, 'TRIAGE', 'COMPLETED', 10, 20)
        cls.make_ticket(cls.visit, 'OPD', 'COMPLETED', 30, 40)
        QueueEvent.objects.create(
            ticket=ticket, event_type='PRIORITY_CHANGED',
            performed_by=cls.nurse, description='Raised: severe pain')
        TriageAssessment.objects.create(
            visit=cls.visit, assessed_by=cls.nurse,
            chief_complaint='High fever', priority=2,
            priority_justification='Temperature 40',
            is_completed=True, completed_at=cls.now)
        Consultation.objects.create(
            visit=cls.visit, doctor=cls.doctor, diagnosis='Malaria')
        LabRequest.objects.create(
            visit=cls.visit, test_name='Blood smear',
            requested_by=cls.doctor, status='COMPLETED',
            result='Parasites seen', completed_by=cls.lab,
            completed_at=cls.now)
        MedicinePrice.objects.create(
            name='Coartem', dosage='20/120', unit_price=Decimal('10'))
        cls.prescription = Prescription.objects.create(
            visit=cls.visit, prescribed_by=cls.doctor)
        item = PrescriptionItem.objects.create(
            prescription=cls.prescription, medicine='Coartem',
            dosage='20/120', instructions='Twice daily',
            quantity_prescribed=30)
        dispense(
            cls.prescription.pk, {item.pk: 10}, 'Rest later', cls.pharmacist)
        service = ServicePrice.objects.create(
            code='C1', name='Consultation fee', category='CONSULTATION',
            unit_price=Decimal('500'))
        cls.bill = cls.visit.bill
        billing.add_service_charge(
            cls.bill.pk, service.pk, 1, cls.cashier)
        cls.payment = billing.record_payment(
            cls.bill.pk, Decimal('250'), 'CASH', cls.cashier)

        cls.ann = cls.make_patient('Ann')
        cls.emergency_visit = Visit.objects.create(patient=cls.ann)
        cls.case = EmergencyCase.objects.create(
            visit=cls.emergency_visit, presenting_problem='Collapse')
        EmergencyCaseEvent.objects.create(
            case=cls.case, event_type='NOTE', performed_by=cls.nurse,
            description='Airway clear')
        LabRequest.objects.create(
            visit=cls.emergency_visit, test_name='Glucose',
            requested_by=cls.doctor)

        cls.waiting_visit = Visit.objects.create(
            patient=cls.make_patient('Wanjiru'))
        cls.waiting = QueueTicket.objects.create(
            visit=cls.waiting_visit, department=cls.departments['TRIAGE'])

    @staticmethod
    def make_patient(first_name):
        return Patient.objects.create(
            first_name=first_name, last_name='Doe',
            date_of_birth='1990-01-01', gender='F')

    @classmethod
    def make_ticket(cls, visit, department, status, waited, served):
        """A ticket whose wait and service lasted the given minutes."""

        ticket = QueueTicket.objects.create(
            visit=visit, department=cls.departments[department],
            status=status)
        called = ticket.created_at + timedelta(minutes=waited)
        QueueTicket.objects.filter(pk=ticket.pk).update(
            called_at=called, started_at=called,
            completed_at=called + timedelta(minutes=served))
        return ticket

    def home(self, user):
        self.client.force_login(user)
        return self.client.get(reverse('staff_dashboard'))

    def stats(self, user):
        return {
            stat['label']: stat['value']
            for stat in self.home(user).context['stats']
        }

    def sections(self, name, first=None, last=None):
        today = timezone.localdate()
        period = Period(first or today, last or today)
        return {s.key: s for s in REPORTS[name][1](period)}

    def report_url(self, name, **query):
        return reverse('reports:report', args=[name], query=query)

    # Dashboards ---------------------------------------------

    def test_dashboard_figures_match_the_records(self):
        expected = {
            self.admin: {
                'Registered Patients': '3', 'Total Visits': '3',
                'Active Visits': '2', 'Completed Visits': '1',
                'Emergency Cases': '1', 'Active Queue Tickets': '1',
                'Laboratory Requests': '2', 'Prescriptions': '1',
                'Total Bills': '1', 'Payments Received': 'KES 250.00',
                'Outstanding Balances': 'KES 350.00',
                'Active Staff': str(len(ROLES)),
            },
            self.receptionist: {
                'Active Visits': '2', 'Waiting Patients': '1',
                'Visits Registered Today': '3', 'New Patients Today': '3',
            },
            self.nurse: {
                'Awaiting Assessment': '1',
                'Delayed Patients': '0', 'Being Assessed': '0',
                'Assessments Completed Today': '1', 'Open Emergencies': '1',
            },
            self.doctor: {
                'Awaiting Consultation': '0',
                'Delayed Patients': '0', 'Under Consultation': '0',
                'Open Emergencies': '1', 'My Lab Results Outstanding': '1',
                'My Prescriptions Not Fully Dispensed': '1',
            },
            self.lab: {
                'Pending Tests': '1', 'Emergency Requests': '1',
                'Tests in Progress': '0', 'Results Outstanding': '1',
                'Completed Today': '1', 'Completed Tests': '1',
            },
            self.pharmacist: {
                'Pending Prescriptions': '0', 'Emergency Prescriptions': '0',
                'Partially Dispensed': '1', 'Fully Dispensed': '0',
            },
            self.cashier: {
                'Unpaid Bills': '0', 'Partially Paid Bills': '1',
                'Paid Bills': '0', 'Received Today': 'KES 250.00',
                'Total Payments Received': 'KES 250.00',
                'Outstanding Balances': 'KES 350.00',
            },
            self.manager: {
                'Waiting Patients': '1', 'Called Patients': '0',
                'Delayed Patients': '0',
                'Receiving Service': '0', 'Completed Today': '1',
                'Average Waiting Today': '10 min',
                'Average Service Today': '20 min',
            },
        }
        for user, figures in expected.items():
            with self.subTest(user=user.username):
                self.assertEqual(self.stats(user), figures)

    def test_dashboards_show_each_role_its_work(self):
        for user, texts in [
            (self.receptionist, ['Wanjiru Doe', 'Not in a queue']),
            (self.nurse, ['Wanjiru Doe', 'Temperature 40', 'Collapse']),
            (self.doctor, ['Parasites seen', '10 of 30', 'Malaria',
                           'Collapse']),
            (self.lab, ['Glucose', 'Emergency', 'Blood smear']),
            (self.pharmacist, ['Coartem', '10 of 30']),
            (self.cashier, [self.payment.receipt_number, 'KES 350.00']),
            (self.manager, ['Wanjiru Doe', 'General Outpatient']),
        ]:
            page = self.home(user)
            for text in texts:
                with self.subTest(user=user.username, text=text):
                    self.assertContains(page, text)

    def test_every_dashboard_link_works_for_every_role(self):
        for username, _, _ in ROLES:
            page = self.home(getattr(self, username))
            self.assertEqual(page.status_code, 200)
            for link in {
                part.split('"')[0].replace('&amp;', '&')
                for part in page.content.decode().split('href="')[1:]
            } - {'/admin/'}:
                if link.startswith('/static/'):
                    continue
                with self.subTest(user=username, link=link):
                    response = self.client.get(link, follow=True)
                    self.assertEqual(response.status_code, 200)
                    # The shared menu must not lead to a refusal either.
                    menu = {
                        part.split('"')[0] for part in
                        response.content.decode().split(
                            'dropdown-item" href="')[1:]
                    }
                    self.assertIn(reverse('change_password'), menu)
                    for inner in menu:
                        self.assertEqual(
                            self.client.get(inner, follow=True).status_code,
                            200, inner)

    def test_registration_buttons_follow_permission(self):
        detail = reverse('patient_detail', args=[self.jane.pk])
        register = reverse('visit_register', args=[self.jane.pk])
        for user, allowed in [(self.receptionist, True), (self.nurse, False)]:
            self.client.force_login(user)
            self.assertEqual(
                register in self.client.get(detail).content.decode(), allowed)
            self.assertEqual(
                reverse('patient_register') in self.client.get(
                    reverse('patient_list')).content.decode(), allowed)

    def test_admin_views_emergencies_but_cannot_act(self):
        self.client.force_login(self.admin)
        page = self.client.get(reverse('emergency:detail', args=[self.case.pk]))
        self.assertContains(page, 'Airway clear')
        for action in ('assign', 'change_status', 'add_note', 'close'):
            url = reverse(f'emergency:{action}', args=[self.case.pk])
            self.assertNotContains(page, url)
            self.assertEqual(self.client.post(url).status_code, 403)

    # Reports ------------------------------------------------

    def test_report_figures_match_the_records(self):
        for name, key, rows in [
            ('patients', 'summary', [
                ('Total registered patients now', 3),
                ('New registrations', 3),
                ('Patients seen (with a visit)', 3)]),
            ('visits', 'summary', [
                ('Total visits', 3), ('Completed visits', 1),
                ('Cancelled visits', 0), ('Active visits', 2),
                ('All active visits now', 2)]),
            ('visits', 'departments', [
                ('General Outpatient', 1), ('Triage', 2), ('Emergency', 1)]),
            ('queues', 'summary', [
                ('Patients waiting now', 1), ('Tickets issued', 3),
                ('Completed tickets', 2), ('Cancelled tickets', 0),
                ('Average waiting time', '20 min'),
                ('Average service time', '30 min')]),
            ('queues', 'departments', [
                ('General Outpatient', 1, 1, 0, 0, '30 min', '40 min'),
                ('Triage', 2, 1, 0, 1, '10 min', '20 min')]),
            ('clinical', 'priorities', [
                ('Routine', 0), ('Priority', 0), ('Urgent', 1)]),
            ('clinical', 'doctors', [('doctor', 1)]),
            ('laboratory', 'dates', [(timezone.localdate(), 2, 1)]),
            ('laboratory', 'tests', [('Blood smear', 1), ('Glucose', 1)]),
            ('pharmacy', 'outstanding', [
                ('Pending prescriptions', 0),
                ('Partially dispensed prescriptions', 1),
                ('Units still to dispense', 20)]),
            ('pharmacy', 'medicines', [('Coartem', '20/120', 1, 10)]),
            ('financial', 'summary', [
                ('Total billed', 600), ('Total payments received', 250),
                ('All outstanding balances now', 350)]),
            ('financial', 'methods', [
                ('Cash', 1, 250), ('M-PESA', 0, 0), ('Card', 0, 0),
                ('Bank Transfer', 0, 0)]),
            ('financial', 'categories', [
                ('Consultation', 1, 500), ('Medicines', 1, 100)]),
            ('financial', 'daily', [(timezone.localdate(), 1, 250)]),
        ]:
            with self.subTest(report=name, table=key):
                self.assertEqual(
                    list(self.sections(name)[key].rows), rows)

    def test_reports_cover_local_days_and_exclude_others(self):
        day = date(2026, 3, 10)
        zone = timezone.get_current_timezone()
        for moment in (  # Nairobi is ahead of UTC, so edges matter.
            datetime(2026, 3, 9, 23, 59), datetime(2026, 3, 10, 0, 0),
            datetime(2026, 3, 10, 23, 59), datetime(2026, 3, 11, 0, 0),
        ):
            visit = Visit.objects.create(patient=self.jane)
            Visit.objects.filter(pk=visit.pk).update(
                visit_date=moment.replace(tzinfo=zone))
        sections = self.sections('visits', day, day)
        self.assertEqual(sections['summary'].rows[0], ('Total visits', 2))
        self.assertEqual(sections['dates'].rows, [(day, 2, 0, 0, 2)])
        self.assertEqual(
            self.sections('financial', day, day)['summary'].rows[1][1], 0)

    def test_period_choices(self):
        today = timezone.localdate()
        for period, first in [
            ('today', today), ('7days', today - timedelta(days=6)),
            ('30days', today - timedelta(days=29)),
            ('month', today.replace(day=1)),
        ]:
            form = PeriodForm({'period': period})
            self.assertTrue(form.is_valid())
            self.assertEqual(form.get_dates(), (first, today))

        self.client.force_login(self.auditor)
        for query, error in [
            ({'start': '2026-05-02', 'end': '2026-05-01'},
             'must not be after'),
            ({'start': '2026-05-02'}, 'Enter both dates'),
            ({'start': 'nonsense', 'end': '2026-05-01'}, 'valid date'),
        ]:
            page = self.client.get(
                self.report_url('visits', period='custom', **query))
            self.assertContains(page, error)
            self.assertEqual(page.context['tables'], [])

    def test_every_report_page_and_export_opens(self):
        self.client.force_login(self.auditor)
        for name in REPORTS:
            for period in ('today', '7days', '30days', 'month'):
                page = self.client.get(self.report_url(name, period=period))
                self.assertEqual(page.status_code, 200)
            for table in page.context['tables']:
                export = reverse(
                    'reports:export', args=[name, table['section'].key],
                    query={'period': 'today'})
                with self.subTest(export=export):
                    response = self.client.get(export)
                    self.assertEqual(response.status_code, 200)
                    lines = response.getvalue().decode('utf-8-sig')
                    self.assertTrue(lines.startswith(
                        table['section'].columns[0]))
        self.assertEqual(
            self.client.get('/reports/unknown/').status_code, 404)

    def test_csv_contents(self):
        PrescriptionItem.objects.update(medicine='=HYPERLINK("x")')
        self.client.force_login(self.admin)

        def csv(name, key):
            return self.client.get(
                reverse('reports:export', args=[name, key])
            ).getvalue().decode('utf-8-sig')

        self.assertIn('Cash,1,250.00', csv('financial', 'methods'))
        self.assertIn(self.visit.visit_number, csv('patients', 'visits'))
        self.assertNotIn('Jane', csv('patients', 'visits'))
        self.assertIn('\'=HYPERLINK', csv('pharmacy', 'medicines'))

    def test_long_listings_are_cut_on_screen_but_exported_in_full(self):
        Visit.objects.bulk_create([
            Visit(patient=self.jane, visit_number=f'VIS-TEST-{n}')
            for n in range(120)
        ])
        self.client.force_login(self.admin)
        self.assertContains(
            self.client.get(self.report_url('patients')),
            'Showing 100 of 123')
        export = self.client.get(
            reverse('reports:export', args=['patients', 'visits']))
        self.assertEqual(len(export.getvalue().splitlines()), 124)

    def test_only_admin_and_auditor_open_reports(self):
        for username, role, _ in ROLES:
            self.client.force_login(getattr(self, username))
            expected = 200 if role in ('ADMIN', 'AUDITOR') else 403
            for url in (
                self.report_url('financial'),
                reverse('reports:export', args=['financial', 'summary']),
            ):
                self.assertEqual(
                    self.client.get(url).status_code, expected, username)

    # Patient history ----------------------------------------

    def test_history_shows_every_kind_of_record(self):
        url = reverse('patient_history', args=[self.jane.pk])
        clinical = [
            self.jane.patient_number, self.visit.visit_number, 'Fever',
            'General Outpatient', 'Raised: severe pain', 'Urgent',
            'Temperature 40', 'Malaria', 'Blood smear', 'Parasites seen',
            'Coartem', '10 of 30 dispensed', 'Rest later',
        ]
        money = [self.bill.bill_number, 'KES 350.00',
                 self.payment.receipt_number]
        self.client.force_login(self.admin)
        page = self.client.get(url)
        for text in clinical + money:
            self.assertContains(page, text)
        self.assertNotContains(page, 'Collapse')  # Another patient.

        # Clinical staff see no financial details.
        for user in (self.doctor, self.nurse):
            self.client.force_login(user)
            page = self.client.get(url)
            for text in clinical:
                self.assertContains(page, text)
            for text in money:
                self.assertNotContains(page, text)

        page = self.client.get(
            reverse('patient_history', args=[self.ann.pk]))
        for text in ('Collapse', 'Airway clear', 'Glucose'):
            self.assertContains(page, text)

    def test_clinicians_see_no_prices_or_bills(self):
        pages = [
            reverse('staff_dashboard'),
            reverse('patient_detail', args=[self.jane.pk]),
            reverse('patient_history', args=[self.jane.pk]),
            reverse('emergency:dashboard'),
        ]
        prescription = reverse(
            'pharmacy:detail', args=[self.prescription.pk])
        for user, extra in [
            (self.doctor, [prescription]), (self.nurse, []),
        ]:
            self.client.force_login(user)
            for page in pages + extra:
                with self.subTest(user=user.username, page=page):
                    response = self.client.get(page)
                    self.assertEqual(response.status_code, 200)
                    self.assertNotContains(response, 'KES')
                    self.assertNotContains(response, 'BILL-')

    def test_reports_are_read_only(self):
        for user in (self.admin, self.auditor):
            self.client.force_login(user)
            for url in (
                reverse('reports:index'), self.report_url('financial'),
                reverse('reports:export', args=['financial', 'summary']),
            ):
                for send in (self.client.post, self.client.put,
                             self.client.delete):
                    self.assertEqual(send(url).status_code, 405)

    def test_administration_link_needs_staff_status(self):
        self.assertNotContains(self.home(self.admin), 'href="/admin/"')
        self.admin.is_staff = True
        self.admin.save()
        self.assertContains(self.home(self.admin), 'href="/admin/"')
        self.assertEqual(self.client.get('/admin/').status_code, 200)

    def test_history_access(self):
        url = reverse('patient_history', args=[self.jane.pk])
        for username, role, _ in ROLES:
            self.client.force_login(getattr(self, username))
            self.assertEqual(
                self.client.get(url).status_code,
                200 if role in ('ADMIN', 'DOCTOR', 'NURSE') else 403,
                username)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)

    def visit_url(self, visit, patient=None):
        return reverse(
            'visit_detail', args=[(patient or visit.patient).pk, visit.pk])

    def test_profile_links_each_visit_to_its_own_page(self):
        second = Visit.objects.create(
            patient=self.jane, reason_for_visit='Follow-up')
        profile = reverse('patient_detail', args=[self.jane.pk])
        for user in (self.admin, self.receptionist, self.nurse,
                     self.doctor, self.manager):
            self.client.force_login(user)
            page = self.client.get(profile)
            for visit, other in [(self.visit, second), (second, self.visit)]:
                url = self.visit_url(visit)
                self.assertContains(
                    page, f'<a href="{url}">{visit.visit_number}</a>',
                    html=True)
                detail = self.client.get(url)
                self.assertContains(detail, visit.visit_number)
                self.assertContains(detail, visit.reason_for_visit)
                self.assertContains(detail, self.jane.patient_number)
                self.assertContains(detail, f'href="{profile}"')
                self.assertNotContains(detail, other.visit_number)

    def test_visit_page_shows_what_each_role_may_see(self):
        tickets = list(self.visit.queue_tickets.values_list(
            'ticket_number', flat=True))
        self.assertEqual(len(tickets), 2)
        clinical = [
            'Temperature 40', 'High fever', 'Raised: severe pain', 'Malaria',
            'Blood smear', 'Parasites seen', 'Coartem', 'Rest later',
        ]
        money = ['KES', self.bill.bill_number, self.payment.receipt_number]
        for user, sees_clinical, sees_money in [
            (self.admin, True, True), (self.doctor, True, False),
            (self.nurse, True, False), (self.receptionist, False, False),
            (self.manager, False, False),
        ]:
            self.client.force_login(user)
            page = self.client.get(self.visit_url(self.visit))
            for texts, allowed in [
                (tickets + ['Completed', 'Fever'], True),
                (clinical, sees_clinical), (money, sees_money),
            ]:
                for text in texts:
                    with self.subTest(user=user.username, text=text):
                        check = (self.assertContains if allowed
                                 else self.assertNotContains)
                        check(page, text)

        # An emergency is clinical too, and empty sections say so.
        url = self.visit_url(self.emergency_visit)
        self.assertNotContains(self.client.get(url), 'Airway clear')
        self.client.force_login(self.nurse)
        page = self.client.get(url)
        for text in ('Airway clear', 'Glucose', 'No queue tickets',
                     'No triage assessment', 'No consultation'):
            self.assertContains(page, text)

    def test_visit_page_access(self):
        url = self.visit_url(self.visit)
        allowed = ('ADMIN', 'RECEPTIONIST', 'NURSE', 'DOCTOR',
                   'QUEUE_MANAGER')
        for username, role, _ in ROLES:
            self.client.force_login(getattr(self, username))
            self.assertEqual(
                self.client.get(url).status_code,
                200 if role in allowed else 403, username)
        # A visit opens only under the patient it belongs to.
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(
            self.visit_url(self.visit, self.ann)).status_code, 404)
        self.client.logout()
        response = self.client.get(url)
        self.assertRedirects(
            response, f"{reverse('staff_login')}?next={url}",
            fetch_redirect_response=False)

    def test_query_counts_do_not_grow_with_records(self):
        """More visits must not mean more queries on the heavy pages."""

        self.client.force_login(self.admin)
        pages = [
            reverse('staff_dashboard'),
            reverse('patient_history', args=[self.jane.pk]),
            self.report_url('visits'),
        ]

        def count():
            from django.db import connection
            from django.test.utils import CaptureQueriesContext
            totals = []
            for page in pages:
                with CaptureQueriesContext(connection, ) as queries:
                    self.client.get(page)
                totals.append(len(queries))
            return totals

        before = count()
        for _ in range(5):
            visit = Visit.objects.create(patient=self.jane)
            self.make_ticket(visit, 'OPD', 'COMPLETED', 5, 5)
            LabRequest.objects.create(visit=visit, test_name='Glucose')
        for earlier, later in zip(before, count()):
            self.assertLessEqual(later, earlier)
