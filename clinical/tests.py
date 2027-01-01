from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from patients.models import Patient, Visit
from queues import services
from queues.models import Department, QueueEvent, QueueTicket

from .models import Consultation, TriageAssessment

NOTES = {
    'history': 'Three days of fever',
    'examination': 'Chest clear',
    'diagnosis': 'Viral illness',
    'treatment_plan': 'Fluids and rest',
    'follow_up': 'Return in a week',
}


class ConsultationWorkflowTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.triage = Department.objects.create(code='TRIAGE', name='Triage')
        cls.opd = Department.objects.create(code='OPD', name='Outpatient')
        cls.receptionist = cls.make_user('reception', 'RECEPTIONIST', cls.opd)
        cls.manager = cls.make_user('manager', 'QUEUE_MANAGER', cls.triage)
        cls.nurse = cls.make_user('nurse', 'NURSE', cls.triage)
        cls.opd_nurse = cls.make_user('opdnurse', 'NURSE', cls.opd)
        cls.doctor = cls.make_user('doctor', 'DOCTOR', cls.opd)
        cls.triage_doctor = cls.make_user('tdoctor', 'DOCTOR', cls.triage)
        cls.patient = Patient.objects.create(
            first_name='Jane', last_name='Doe',
            date_of_birth='1990-01-01', gender='F',
        )

    @staticmethod
    def make_user(username, role, department):
        return User.objects.create_user(
            username, password='test-pass', role=role,
            assigned_department=department,
        )

    def opd_ticket(self, status=QueueTicket.Status.WAITING, **kwargs):
        visit = Visit.objects.create(patient=self.patient)
        return QueueTicket.objects.create(
            visit=visit, department=self.opd, status=status, **kwargs
        )

    def in_service_ticket(self):
        return self.opd_ticket(QueueTicket.Status.IN_SERVICE)

    def post_consultation(self, ticket, action, **overrides):
        return self.client.post(
            reverse('clinical:consultation', args=[ticket.pk]),
            {**NOTES, **overrides, 'action': action},
        )

    def assert_still_open(self, ticket):
        ticket.refresh_from_db()
        ticket.visit.refresh_from_db()
        self.assertEqual(ticket.status, QueueTicket.Status.IN_SERVICE)
        self.assertEqual(ticket.visit.status, Visit.Status.OPEN)
        self.assertIsNone(ticket.visit.completed_at)

    def test_full_journey_from_registration_to_closed_visit(self):
        self.client.force_login(self.receptionist)
        self.client.post(
            reverse('visit_register', args=[self.patient.pk]),
            {'reason_for_visit': 'Fever'},
        )
        triage_ticket = QueueTicket.objects.get()
        self.assertEqual(triage_ticket.department, self.triage)

        services.call_next_ticket(self.triage.pk, self.manager)
        services.start_service(triage_ticket.pk, self.nurse)
        self.client.force_login(self.nurse)
        self.client.post(
            reverse('clinical:triage_assessment', args=[triage_ticket.pk]),
            {
                'chief_complaint': 'Fever',
                'priority': '2',
                'priority_justification': 'High fever',
            },
        )
        ticket = QueueTicket.objects.get(department=self.opd)
        self.assertEqual(ticket.priority, 2)
        ticket.visit.refresh_from_db()
        self.assertEqual(ticket.visit.status, Visit.Status.OPEN)

        self.client.force_login(self.doctor)
        self.client.post(reverse('clinical:consultation_call_next'))
        response = self.client.post(
            reverse('clinical:consultation_start', args=[ticket.pk])
        )
        page = reverse('clinical:consultation', args=[ticket.pk])
        self.assertRedirects(response, page)
        self.post_consultation(ticket, 'complete')

        ticket.refresh_from_db()
        visit = ticket.visit
        visit.refresh_from_db()
        self.assertEqual(ticket.status, QueueTicket.Status.COMPLETED)
        self.assertEqual(visit.status, Visit.Status.COMPLETED)
        self.assertEqual(visit.completed_at, ticket.completed_at)
        self.assertEqual(visit.consultation.doctor, self.doctor)
        for field, value in NOTES.items():
            self.assertEqual(getattr(visit.consultation, field), value)
        self.assertTrue(QueueEvent.objects.filter(
            ticket=ticket, event_type='COMPLETED', performed_by=self.doctor,
        ).exists())
        self.assertTrue(
            TriageAssessment.objects.filter(visit=visit).exists()
        )

        # The finished record is readable but no longer editable.
        self.assertContains(self.client.get(page), 'Viral illness')
        self.post_consultation(ticket, 'save', diagnosis='Changed')
        visit.consultation.refresh_from_db()
        self.assertEqual(visit.consultation.diagnosis, 'Viral illness')

    def test_doctor_calls_highest_priority_first(self):
        self.opd_ticket()
        urgent = self.opd_ticket(priority=2)
        called = services.call_next_ticket(self.opd.pk, self.doctor)
        self.assertEqual(called, urgent)

    def test_doctor_calling_is_limited_to_own_opd_department(self):
        for doctor in (self.doctor, self.triage_doctor):
            with self.assertRaises(PermissionError):
                services.call_next_ticket(self.triage.pk, doctor)

    def test_receptionist_can_still_call_opd_patients(self):
        ticket = self.opd_ticket()
        self.assertEqual(
            services.call_next_ticket(self.opd.pk, self.receptionist), ticket
        )

    def test_notes_can_be_saved_without_closing_the_visit(self):
        ticket = self.in_service_ticket()
        self.client.force_login(self.doctor)
        self.post_consultation(ticket, 'save', diagnosis='')
        self.post_consultation(ticket, 'save', diagnosis='', history='More')
        self.assertEqual(Consultation.objects.get().history, 'More')
        self.assert_still_open(ticket)

    def test_completion_requires_a_diagnosis(self):
        ticket = self.in_service_ticket()
        self.client.force_login(self.doctor)
        response = self.post_consultation(ticket, 'complete', diagnosis='  ')
        self.assertContains(response, 'This field is required')
        self.assertContains(response, 'Three days of fever')
        self.assertFalse(Consultation.objects.exists())
        self.assert_still_open(ticket)

    def test_queue_page_cannot_bypass_the_consultation(self):
        ticket = self.in_service_ticket()
        url = reverse('queues:complete_service', args=[ticket.pk])
        self.client.force_login(self.doctor)
        self.client.post(url)
        self.assert_still_open(ticket)
        Consultation.objects.create(
            visit=ticket.visit, doctor=self.doctor, diagnosis=''
        )
        self.client.post(url)
        self.assert_still_open(ticket)

    def test_opd_nurse_cannot_close_a_visit(self):
        ticket = self.in_service_ticket()
        Consultation.objects.create(
            visit=ticket.visit, doctor=self.doctor, diagnosis='Done'
        )
        with self.assertRaises(PermissionError):
            services.complete_service(ticket.pk, self.opd_nurse)
        self.assert_still_open(ticket)

    def test_active_ticket_elsewhere_blocks_closure(self):
        ticket = self.in_service_ticket()
        QueueTicket.objects.create(visit=ticket.visit, department=self.triage)
        self.client.force_login(self.doctor)
        response = self.post_consultation(ticket, 'complete')
        self.assertContains(response, 'active ticket in another queue')
        self.assertFalse(Consultation.objects.exists())
        self.assert_still_open(ticket)

    def test_failure_while_closing_rolls_everything_back(self):
        ticket = self.in_service_ticket()
        self.client.force_login(self.doctor)
        with patch.object(Visit, 'save', side_effect=ValueError('boom')):
            self.post_consultation(ticket, 'complete')
        self.assertFalse(Consultation.objects.exists())
        self.assertFalse(QueueEvent.objects.exists())
        self.assert_still_open(ticket)

    def test_consultation_needs_the_patient_in_service(self):
        for status in ('WAITING', 'CALLED'):
            ticket = self.opd_ticket(status)
            self.client.force_login(self.doctor)
            response = self.client.get(
                reverse('clinical:consultation', args=[ticket.pk])
            )
            self.assertRedirects(
                response, reverse('clinical:consultation_dashboard')
            )
            self.post_consultation(ticket, 'save')
        self.assertFalse(Consultation.objects.exists())

    def test_only_opd_doctors_reach_consultation_pages(self):
        ticket = self.in_service_ticket()
        urls = [
            reverse('clinical:consultation_dashboard'),
            reverse('clinical:consultation', args=[ticket.pk]),
        ]
        for user in (self.receptionist, self.manager, self.nurse,
                     self.opd_nurse, self.triage_doctor):
            self.client.force_login(user)
            for url in urls:
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.get(url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(urls[0]).status_code, 302)

    def test_pages_offer_the_right_actions(self):
        self.opd_ticket()
        called = self.opd_ticket(QueueTicket.Status.CALLED)
        active = self.in_service_ticket()
        consult_url = reverse('clinical:consultation', args=[active.pk])
        complete_url = reverse('queues:complete_service', args=[active.pk])

        self.client.force_login(self.doctor)
        page = self.client.get(reverse('clinical:consultation_dashboard'))
        self.assertContains(page, 'Call Next Patient')
        self.assertContains(page, consult_url)
        self.assertContains(
            page, reverse('clinical:consultation_start', args=[called.pk])
        )
        queue = self.client.get(reverse('queues:dashboard'))
        self.assertContains(queue, 'Call Next Patient')
        self.assertContains(queue, consult_url)
        self.assertNotContains(queue, complete_url)
        home = self.client.get(reverse('staff_dashboard'))
        self.assertContains(home, reverse('clinical:consultation_dashboard'))

        self.client.force_login(self.opd_nurse)
        queue = self.client.get(reverse('queues:dashboard'))
        self.assertNotContains(queue, 'Call Next Patient')
        self.assertNotContains(queue, consult_url)
        self.assertNotContains(queue, complete_url)

    def test_previous_consultations_are_shown(self):
        old = self.opd_ticket(QueueTicket.Status.COMPLETED)
        Consultation.objects.create(
            visit=old.visit, doctor=self.doctor, diagnosis='Old sprain'
        )
        ticket = self.in_service_ticket()
        self.client.force_login(self.doctor)
        self.assertContains(
            self.client.get(
                reverse('clinical:consultation', args=[ticket.pk])
            ),
            'Old sprain',
        )

    def test_pages_survive_deleted_staff_accounts(self):
        old = self.opd_ticket(QueueTicket.Status.COMPLETED)
        Consultation.objects.create(
            visit=old.visit, doctor=None, diagnosis='Old sprain'
        )
        ticket = self.in_service_ticket()
        TriageAssessment.objects.create(
            visit=ticket.visit, assessed_by=None, chief_complaint='Pain'
        )
        self.client.force_login(self.doctor)
        for item in (old, ticket):
            response = self.client.get(
                reverse('clinical:consultation', args=[item.pk])
            )
            self.assertContains(response, 'Unknown staff member')

    def test_triage_form_starts_from_the_ticket_priority(self):
        visit = Visit.objects.create(patient=self.patient)
        ticket = QueueTicket.objects.create(
            visit=visit, department=self.triage, priority=2,
            status=QueueTicket.Status.IN_SERVICE,
        )
        self.client.force_login(self.nurse)
        response = self.client.get(
            reverse('clinical:triage_assessment', args=[ticket.pk])
        )
        self.assertContains(
            response, '<option value="2" selected>Urgent</option>', html=True
        )
