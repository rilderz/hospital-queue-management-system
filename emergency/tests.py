from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from clinical.models import Consultation, TriageAssessment
from patients.models import Patient, Visit
from queues.models import Department, QueueEvent, QueueTicket
from queues.services import call_next_ticket, create_queue_ticket

from . import services
from .models import EmergencyCase, EmergencyCaseEvent


class EmergencyTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.triage = Department.objects.create(code='TRIAGE', name='Triage')
        cls.opd = Department.objects.create(code='OPD', name='Outpatient')
        for name, role, department in [
            ('receptionist', 'RECEPTIONIST', cls.opd),
            ('manager', 'QUEUE_MANAGER', cls.triage),
            ('nurse', 'NURSE', cls.triage),
            ('doctor', 'DOCTOR', cls.opd),
            ('lab', 'LABORATORY', None),
            ('admin', 'ADMIN', None),
        ]:
            setattr(cls, name, User.objects.create_user(
                name, password='test-pass', role=role,
                assigned_department=department,
            ))
        cls.patient = Patient.objects.create(
            first_name='Jane', last_name='Doe',
            date_of_birth='1990-01-01', gender='F',
        )

    def queue(self, department=None, status='WAITING', visit=None):
        return QueueTicket.objects.create(
            visit=visit or Visit.objects.create(patient=self.patient),
            department=department or self.triage, status=status,
        )

    def open_case(self, actor=None):
        return services.open_emergency_case(
            self.patient.pk, 'Chest pain', actor or self.nurse
        )

    def url(self, name, case):
        return reverse(f'emergency:{name}', args=[case.pk])

    def test_full_case_through_the_pages(self):
        self.client.force_login(self.receptionist)
        response = self.client.post(
            reverse('emergency:register', args=[self.patient.pk]),
            {'presenting_problem': 'Collapsed'}, follow=True,
        )
        case = EmergencyCase.objects.get()
        self.assertContains(response, case.case_number)
        self.assertEqual(case.patient, self.patient)
        self.assertFalse(QueueTicket.objects.exists())

        self.client.force_login(self.nurse)
        self.assertContains(
            self.client.get(reverse('emergency:dashboard')), case.case_number
        )
        self.client.post(
            self.url('change_status', case), {'status': 'IN_TREATMENT'}
        )
        self.client.post(self.url('add_note', case), {'note': 'IV line in'})
        self.client.post(
            self.url('assign', case), {'clinician': self.doctor.pk}
        )
        self.client.post(
            self.url('change_status', case), {'status': 'OBSERVATION'}
        )

        self.client.force_login(self.doctor)
        response = self.client.post(
            self.url('close', case),
            {'outcome': 'ADMITTED', 'summary': 'To ward'}, follow=True,
        )
        self.assertContains(response, 'IV line in')
        self.assertContains(response, 'To ward')
        self.assertNotContains(response, self.url('add_note', case))

        case.refresh_from_db()
        self.assertEqual(case.status, 'CLOSED')
        self.assertEqual(case.assigned_clinician, self.doctor)
        self.assertEqual(case.closed_by, self.doctor)
        self.assertIsNotNone(case.treatment_started_at)
        self.assertEqual(case.visit.status, 'COMPLETED')
        self.assertEqual(case.visit.completed_at, case.closed_at)
        self.assertEqual(
            list(case.events.order_by('id').values_list(
                'event_type', flat=True)),
            ['REGISTERED', 'STATUS_CHANGED', 'ASSIGNED', 'NOTE',
             'ASSIGNED', 'STATUS_CHANGED', 'CLOSED'],
        )

    def test_queued_patient_leaves_the_queue_and_keeps_the_visit(self):
        for status in ('WAITING', 'CALLED', 'IN_SERVICE'):
            with self.subTest(status=status):
                ticket = self.queue(self.opd, status)
                TriageAssessment.objects.create(
                    visit=ticket.visit, chief_complaint='Earlier complaint'
                )
                Consultation.objects.create(
                    visit=ticket.visit, diagnosis='', history='Draft notes'
                )
                case = self.open_case()
                ticket.refresh_from_db()
                self.assertEqual(case.visit, ticket.visit)
                self.assertEqual(ticket.status, 'CANCELLED')
                event = QueueEvent.objects.get(ticket=ticket)
                self.assertEqual(event.event_type, 'CANCELLED')
                self.assertEqual(event.previous_status, status)
                self.client.force_login(self.doctor)
                page = self.client.get(self.url('detail', case))
                self.assertContains(page, 'Earlier complaint')
                self.assertContains(page, 'Draft notes')
                services.close_case(
                    case.pk, 'DISCHARGED', 'Done', self.doctor
                )

    def test_registration_confirms_before_cancelling_a_ticket(self):
        ticket = self.queue()
        self.client.force_login(self.receptionist)
        url = reverse('emergency:register', args=[self.patient.pk])
        self.assertContains(
            self.client.get(url),
            f'Queue ticket {ticket.ticket_number} will be cancelled.')
        data = {'presenting_problem': 'Collapsed'}
        self.assertContains(
            self.client.post(url, data), 'Confirm the cancellation')
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, 'WAITING')
        self.assertFalse(EmergencyCase.objects.exists())
        self.client.post(url, {**data, 'confirmed': 'yes'})
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, 'CANCELLED')
        self.assertTrue(EmergencyCase.objects.exists())

    def test_other_queued_visits_are_cancelled(self):
        older, newer = self.queue(), self.queue()
        case = self.open_case()
        older.visit.refresh_from_db()
        self.assertEqual(case.visit, newer.visit)
        self.assertEqual(older.visit.status, 'CANCELLED')
        self.assertFalse(QueueTicket.objects.filter(
            status='WAITING').exists())

    def test_other_patients_stay_queued(self):
        other = Patient.objects.create(
            first_name='Sam', last_name='Roe',
            date_of_birth='1980-01-01', gender='M',
        )
        ticket = self.queue(visit=Visit.objects.create(patient=other))
        self.open_case()
        self.assertEqual(
            call_next_ticket(self.triage.pk, self.manager), ticket
        )

    def test_patient_with_open_case_cannot_duplicate_or_queue(self):
        case = self.open_case()
        with self.assertRaises(ValueError):
            self.open_case()
        with self.assertRaises(ValueError):
            create_queue_ticket(
                case.visit_id, self.triage.pk, self.receptionist
            )
        self.client.force_login(self.receptionist)
        response = self.client.post(
            reverse('visit_register', args=[self.patient.pk]),
            {'reason_for_visit': 'Cough'},
        )
        self.assertContains(response, 'open emergency case')
        self.assertEqual(Visit.objects.count(), 1)

    def test_patient_can_queue_again_after_closure(self):
        case = self.open_case()
        services.close_case(case.pk, 'DISCHARGED', 'Done', self.doctor)
        self.client.force_login(self.receptionist)
        self.client.post(
            reverse('visit_register', args=[self.patient.pk]),
            {'reason_for_visit': 'Review'},
        )
        self.assertEqual(QueueTicket.objects.get().department, self.triage)

    def test_page_permissions(self):
        case = self.open_case()
        register = reverse('emergency:register', args=[self.patient.pk])
        pages = [reverse('emergency:dashboard'), self.url('detail', case)]
        for user, can_register, can_view in [
            (self.receptionist, 200, 403), (self.admin, 200, 200),
            (self.nurse, 200, 200), (self.doctor, 200, 200),
            (self.manager, 403, 403), (self.lab, 403, 403),
        ]:
            self.client.force_login(user)
            with self.subTest(user=user.username):
                self.assertEqual(
                    self.client.get(register).status_code, can_register)
                for page in pages:
                    self.assertEqual(
                        self.client.get(page).status_code, can_view)
        self.client.force_login(self.receptionist)
        for action in ('assign', 'change_status', 'add_note', 'close'):
            self.assertEqual(
                self.client.post(self.url(action, case)).status_code, 403)

    def test_service_rules(self):
        case = self.open_case()
        with self.assertRaises(PermissionError):
            services.close_case(case.pk, 'DISCHARGED', 'Done', self.nurse)
        with self.assertRaises(PermissionError):
            services.add_case_note(case.pk, 'x', self.receptionist)
        for status in ('OBSERVATION', 'CLOSED', 'NONSENSE', None):
            with self.assertRaises(ValueError):
                services.change_case_status(case.pk, status, self.nurse)
        with self.assertRaises(ValueError):
            services.assign_clinician(case.pk, self.lab, self.nurse)
        with self.assertRaises(ValueError):
            services.close_case(case.pk, 'DISCHARGED', ' ', self.doctor)
        services.close_case(case.pk, 'LEFT', 'Walked out', self.doctor)
        for call in (
            lambda: services.add_case_note(case.pk, 'late', self.nurse),
            lambda: services.close_case(
                case.pk, 'LEFT', 'again', self.doctor),
        ):
            with self.assertRaises(ValueError):
                call()

    def test_failed_closure_keeps_typed_text_and_changes_nothing(self):
        case = self.open_case()
        self.client.force_login(self.doctor)
        response = self.client.post(
            self.url('close', case), {'outcome': '', 'summary': 'My summary'}
        )
        self.assertContains(response, 'My summary')
        with patch.object(Visit, 'save', side_effect=ValueError('boom')):
            self.client.post(self.url('close', case), {
                'outcome': 'DISCHARGED', 'summary': 'My summary'})
        case.refresh_from_db()
        self.assertEqual(case.status, 'WAITING')
        self.assertEqual(case.visit.status, 'OPEN')

    def test_history_cannot_be_edited_or_deleted(self):
        event = EmergencyCaseEvent.objects.get(case=self.open_case())
        with self.assertRaises(ValueError):
            event.save()
        with self.assertRaises(ValueError):
            event.delete()

    def test_queue_pages_link_to_emergency_registration(self):
        self.queue()
        self.queue(self.opd)
        link = reverse('emergency:register', args=[self.patient.pk])
        for user, page in [
            (self.nurse, 'clinical:triage_dashboard'),
            (self.doctor, 'clinical:consultation_dashboard'),
        ]:
            self.client.force_login(user)
            self.assertContains(self.client.get(reverse(page)), link)
            self.assertContains(
                self.client.get(reverse('staff_dashboard')),
                reverse('emergency:dashboard'),
            )
