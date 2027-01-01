from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from clinical.models import Consultation, TriageAssessment
from emergency.models import EmergencyCase
from laboratory.models import LabRequest
from pharmacy.models import Prescription
from queues.models import Department, QueueEvent, QueueTicket

from .models import Patient, Visit, VisitClosure
from .services import close_visit


class VisitClosureTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.opd = Department.objects.create(code='OPD', name='Outpatient')
        for role in User.Role.values:
            setattr(cls, role.lower(), User.objects.create_user(
                role.lower(), password='test-pass', role=role,
                assigned_department=cls.opd))
        cls.patient = Patient.objects.create(
            first_name='Jane', last_name='Doe',
            date_of_birth='1990-01-01', gender='F')

    def setUp(self):
        self.visit = self.make_visit()
        self.ticket = QueueTicket.objects.create(
            visit=self.visit, department=self.opd, status='COMPLETED')
        QueueEvent.objects.create(
            ticket=self.ticket, event_type='COMPLETED',
            performed_by=self.doctor, description='Finished')

    def make_visit(self, **kwargs):
        return Visit.objects.create(
            patient=self.patient, reason_for_visit='Cough', **kwargs)

    def url(self, visit=None, name='visit_close'):
        return reverse(
            name, args=[self.patient.pk, (visit or self.visit).pk])

    def post(self, visit=None, **data):
        return self.client.post(
            self.url(visit),
            {'reason': 'Patient left', 'confirmed': 'yes', **data},
            follow=True)

    def assertStillOpen(self, visit=None):
        visit = visit or self.visit
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'OPEN')
        self.assertFalse(VisitClosure.objects.filter(visit=visit).exists())

    def test_administrator_closes_a_visit_and_it_is_recorded(self):
        tickets = list(QueueTicket.objects.values())
        events = list(QueueEvent.objects.values())
        other = Visit.objects.filter(pk=self.make_visit().pk)
        untouched = other.values().get()

        self.client.force_login(self.admin)
        home = self.client.get(reverse('staff_dashboard'))
        self.assertContains(home, self.url(name='visit_detail'))
        self.assertContains(
            self.client.get(self.url(name='visit_detail')), self.url())
        page = self.post(reason='  Patient left  ')
        self.assertContains(page, 'has been closed as cancelled.')
        self.assertContains(page, 'Patient left')
        self.assertNotContains(page, self.url())

        closure = VisitClosure.objects.get()
        self.assertEqual(
            (closure.visit, closure.closed_by, closure.reason,
             closure.previous_status, closure.new_status),
            (self.visit, self.admin, 'Patient left', 'OPEN', 'CANCELLED'))
        self.assertIsNotNone(closure.closed_at)

        # Everything recorded earlier is exactly as it was.
        self.assertEqual(list(QueueTicket.objects.values()), tickets)
        self.assertEqual(list(QueueEvent.objects.values()), events)
        self.assertEqual(other.values().get(), untouched)
        registered = self.visit.visit_date
        self.visit.refresh_from_db()
        self.assertEqual(
            (self.visit.status, self.visit.visit_date,
             self.visit.reason_for_visit, self.visit.completed_at),
            ('CANCELLED', registered, 'Cough', None))

        # A second attempt is refused and the record cannot be changed.
        self.assertContains(
            self.post(reason='Again'), 'The visit is cancelled.')
        self.assertEqual(VisitClosure.objects.get().reason, 'Patient left')
        with self.assertRaises(ValueError):
            closure.save()
        with self.assertRaises(ValueError):
            closure.delete()

        # Auditors read it in the visit report; reception sees no reason.
        self.client.force_login(self.auditor)
        self.assertContains(self.client.get(
            reverse('reports:report', args=['visits'])), 'Patient left')
        self.client.force_login(self.receptionist)
        page = self.client.get(self.url(name='visit_detail'))
        self.assertContains(page, 'Closed by Administrator')
        self.assertNotContains(page, 'Patient left')

    def test_only_a_diagnosis_makes_the_visit_completed(self):
        consultation = Consultation.objects.create(
            visit=self.visit, doctor=self.doctor, diagnosis='Malaria')
        before = Consultation.objects.values().get()
        closure = close_visit(self.visit.pk, 'Never closed', self.admin)
        self.visit.refresh_from_db()
        self.assertEqual(closure.new_status, 'COMPLETED')
        self.assertEqual(self.visit.status, 'COMPLETED')
        self.assertIsNotNone(self.visit.completed_at)
        self.assertEqual(
            Consultation.objects.values().get(pk=consultation.pk), before)

    def test_only_administrators_can_close(self):
        for role in User.Role.values:
            if role == 'ADMIN':
                continue
            with self.subTest(role=role):
                user = getattr(self, role.lower())
                self.client.force_login(user)
                self.assertEqual(self.post().status_code, 403)
                self.assertNotContains(
                    self.client.get(
                        reverse('staff_dashboard')),
                    'Open Visits Without a Queue Ticket')
                page = self.client.get(self.url(name='visit_detail'))
                if page.status_code == 200:
                    self.assertNotContains(page, 'Close Visit')
                with self.assertRaises(PermissionError):
                    close_visit(self.visit.pk, 'Left', user)
        self.client.logout()
        self.assertEqual(
            self.client.post(self.url()).status_code, 302)
        with self.assertRaises(PermissionError):
            close_visit(self.visit.pk, 'Left')
        self.assertStillOpen()

    def test_reason_confirmation_and_post_are_required(self):
        self.client.force_login(self.admin)
        for data, message in [
            ({'reason': ' '}, 'A reason is required to close this visit.'),
            ({'reason': 'x' * 301}, '300 characters or fewer'),
            ({'confirmed': ''}, 'Confirm the closure before continuing.'),
        ]:
            self.assertContains(self.post(**data), message)
        self.assertEqual(self.client.get(self.url()).status_code, 405)
        other = Patient.objects.create(
            first_name='Ann', last_name='Doe',
            date_of_birth='1990-01-01', gender='F')
        self.assertEqual(self.client.post(reverse(
            'visit_close', args=[other.pk, self.visit.pk],
        )).status_code, 404)
        self.assertStillOpen()

    def test_unfinished_work_blocks_closure(self):
        self.client.force_login(self.admin)

        def triage(visit, done):
            TriageAssessment.objects.create(
                visit=visit, chief_complaint='Cough', is_completed=done)

        def consult(visit, diagnosis):
            Consultation.objects.create(visit=visit, diagnosis=diagnosis)

        cases = [
            (lambda v, s=s: QueueTicket.objects.create(
                visit=v, department=self.opd, status=s),
             'active queue ticket')
            for s in ('WAITING', 'CALLED', 'IN_SERVICE')
        ] + [
            (lambda v: EmergencyCase.objects.create(
                visit=v, presenting_problem='Collapse'), 'emergency case'),
            (lambda v: triage(v, False), 'triage assessment is not'),
            (lambda v: triage(v, True), 'has no consultation'),
            (lambda v: consult(v, ' '), 'has no diagnosis'),
        ] + [
            (lambda v, s=s: LabRequest.objects.create(
                visit=v, test_name='Widal', status=s), 'laboratory request')
            for s in ('PENDING', 'IN_PROGRESS')
        ] + [
            (lambda v, s=s: Prescription.objects.create(
                visit=v, status=s), 'not fully dispensed')
            for s in ('PENDING', 'PARTIAL')
        ]
        for add_work, message in cases:
            with self.subTest(message=message):
                visit = self.make_visit()
                add_work(visit)
                page = self.client.get(self.url(visit, 'visit_detail'))
                self.assertContains(page, message)
                self.assertNotContains(page, self.url(visit))
                self.assertContains(self.post(visit), 'cannot be closed')
                self.assertStillOpen(visit)

    def test_finished_visits_cannot_be_closed(self):
        self.client.force_login(self.admin)
        for status in ('COMPLETED', 'CANCELLED', 'IN_PROGRESS'):
            visit = self.make_visit(status=status)
            self.assertContains(self.post(visit), 'cannot be closed')
            visit.refresh_from_db()
            self.assertEqual(visit.status, status)
        self.assertFalse(VisitClosure.objects.exists())
