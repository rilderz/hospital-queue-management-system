from datetime import timedelta

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clinical.models import TriageAssessment
from patients.models import Patient, Visit

from . import services
from .models import Department, QueueEvent, QueueTicket


class QueueTestCase(TestCase):
    """Departments, staff and helpers for the queue tests."""

    @classmethod
    def setUpTestData(cls):
        cls.triage = Department.objects.create(code='TRIAGE', name='Triage')
        cls.opd = Department.objects.create(code='OPD', name='Outpatient')
        for name, role, department in [
            ('receptionist', 'RECEPTIONIST', cls.opd),
            ('manager', 'QUEUE_MANAGER', cls.triage),
            ('nurse', 'NURSE', cls.triage),
            ('nurse2', 'NURSE', cls.triage),
            ('doctor', 'DOCTOR', cls.opd),
            ('lab', 'LABORATORY', cls.triage),
            ('admin', 'ADMIN', None),
            ('cashier', 'CASHIER', None),
        ]:
            setattr(cls, name, User.objects.create_user(
                name, password='test-pass', role=role,
                assigned_department=department,
            ))

    def patient(self):
        return Patient.objects.create(
            first_name='Jane', last_name='Doe',
            date_of_birth='1990-01-01', gender='F',
        )

    def ticket(self, status='WAITING', department=None, **kwargs):
        return QueueTicket.objects.create(
            visit=Visit.objects.create(patient=self.patient()),
            department=department or self.triage, status=status, **kwargs,
        )


class QueueTests(QueueTestCase):

    def register(self, patient):
        self.client.force_login(self.receptionist)
        return self.client.post(
            reverse('visit_register', args=[patient.pk]),
            {'reason_for_visit': 'Cough'},
        )

    def assess(self, ticket, **data):
        self.client.force_login(self.nurse)
        return self.client.post(
            reverse('clinical:triage_assessment', args=[ticket.pk]),
            {'chief_complaint': 'Cough', 'priority': '0',
             'priority_justification': 'Stable and alert', **data},
        )

    def test_patient_cannot_be_queued_twice(self):
        patient = self.patient()
        self.register(patient)
        response = self.register(patient)
        self.assertContains(response, 'already in the Triage queue')
        self.assertEqual(Visit.objects.count(), 1)

        ticket = QueueTicket.objects.get()
        services.cancel_ticket(ticket.pk, 'Left', self.manager)
        self.register(patient)
        self.assertEqual(
            QueueTicket.objects.filter(status='WAITING').count(), 1)

    def test_cancelling_ends_the_visit_and_is_logged(self):
        for status in ('WAITING', 'CALLED', 'IN_SERVICE'):
            ticket = self.ticket(status)
            self.client.force_login(self.manager)
            url = reverse('queues:cancel_ticket', args=[ticket.pk])
            page = self.client.get(reverse('queues:dashboard'))
            self.assertContains(page, url)
            self.assertContains(page, 'CANCEL this ticket?')
            self.assertContains(
                page, '<button type="submit" class="btn btn-danger">CANCEL'
                '</button>', html=True)
            # Nothing happens until the confirmation is accepted.
            self.assertContains(
                self.client.post(url, {'reason': 'Left'}, follow=True),
                'Confirm the cancellation before continuing.')
            self.assertFalse(QueueEvent.objects.filter(ticket=ticket).exists())
            self.assertContains(
                self.client.post(
                    url, {'reason': 'Did not respond', 'confirmed': 'yes'},
                    follow=True),
                f'Ticket {ticket.ticket_number} has been cancelled.')
            ticket.refresh_from_db()
            self.assertEqual(ticket.status, 'CANCELLED')
            self.assertEqual(ticket.visit.status, 'CANCELLED')
            event = QueueEvent.objects.get(ticket=ticket)
            self.assertEqual(
                (event.event_type, event.performed_by, event.previous_status),
                ('CANCELLED', self.manager, status))
            self.assertIn('Did not respond', event.description)

    def test_cancel_rules(self):
        ticket = self.ticket()
        with self.assertRaises(ValueError):
            services.cancel_ticket(ticket.pk, '  ', self.manager)
        for user in (self.doctor, self.receptionist, self.lab):
            with self.assertRaises(PermissionError):
                services.cancel_ticket(ticket.pk, 'Left', user)
        for status in ('COMPLETED', 'CANCELLED'):
            with self.assertRaises(ValueError):
                services.cancel_ticket(
                    self.ticket(status).pk, 'Left', self.manager)
        services.cancel_ticket(ticket.pk, 'Left', self.admin)

        # Reception cannot end a consultation that has started.
        ticket = self.ticket('IN_SERVICE', self.opd)
        with self.assertRaises(PermissionError):
            services.cancel_ticket(ticket.pk, 'Left', self.receptionist)
        services.cancel_ticket(ticket.pk, 'Left', self.doctor)

    def test_repeated_cancellation_is_rejected_and_history_kept(self):
        ticket = self.ticket()
        services.cancel_ticket(ticket.pk, 'Left', self.manager)
        with self.assertRaisesMessage(
                ValueError, 'This ticket has already been cancelled.'):
            services.cancel_ticket(ticket.pk, 'Again', self.manager)
        event = QueueEvent.objects.get(ticket=ticket)
        self.assertIn('Left', event.description)
        done = self.ticket('COMPLETED')
        with self.assertRaisesMessage(
                ValueError, 'cannot be cancelled because it is completed'):
            services.cancel_ticket(done.pk, 'Left', self.manager)
        with self.assertRaisesMessage(ValueError, '300 characters'):
            services.cancel_ticket(self.ticket().pk, 'x' * 301, self.manager)

    def test_django_admin_cannot_cancel_or_delete_tickets(self):
        ticket = self.ticket()
        boss = User.objects.create_superuser('boss', password='test-pass')
        self.client.force_login(boss)
        page = reverse('admin:queues_queueticket_change', args=[ticket.pk])
        self.assertNotContains(self.client.get(page), 'name="status"')
        self.client.post(page, {
            'visit': ticket.visit_id, 'department': ticket.department_id,
            'priority': ticket.priority, 'status': 'CANCELLED',
        })
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, 'WAITING')
        self.assertEqual(self.client.post(reverse(
            'admin:queues_queueticket_delete', args=[ticket.pk],
        ), {'post': 'yes'}).status_code, 403)

    def test_patient_who_left_during_service_can_register_again(self):
        patient = self.patient()
        self.register(patient)
        QueueTicket.objects.update(status='IN_SERVICE')
        services.cancel_ticket(
            QueueTicket.objects.get().pk, 'Walked out', self.nurse)
        self.register(patient)
        self.assertEqual(
            QueueTicket.objects.filter(status='WAITING').count(), 1)

    def test_receptionist_at_any_desk_can_register_visits(self):
        for department in (
            Department.objects.create(code='PHARM', name='Pharmacy'), None,
        ):
            self.receptionist.assigned_department = department
            self.receptionist.save()
            self.register(self.patient())
        self.assertEqual(
            QueueTicket.objects.filter(department=self.triage).count(), 2)

    def test_triage_queue_offers_the_assessment_not_completion(self):
        ticket = self.ticket('IN_SERVICE')
        self.client.force_login(self.nurse)
        response = self.client.get(reverse('queues:dashboard'))
        self.assertContains(
            response, reverse('clinical:triage_assessment', args=[ticket.pk]))
        self.assertNotContains(
            response, reverse('queues:complete_service', args=[ticket.pk]))

    def test_triage_page_shows_each_message_once(self):
        self.client.force_login(self.nurse)
        self.client.post(reverse('queues:call_next'), {
            'department_id': self.triage.pk})
        response = self.client.get(reverse('clinical:triage_dashboard'))
        self.assertContains(
            response, 'not authorized to call the next patient', count=1)

    def test_triage_form_labels_name_their_fields(self):
        ticket = self.ticket('IN_SERVICE')
        self.client.force_login(self.nurse)
        response = self.client.get(
            reverse('clinical:triage_assessment', args=[ticket.pk]))
        for field in response.context['form'].visible_fields():
            self.assertContains(response, f'for="{field.id_for_label}"')

    def test_undo_skips_patients_who_have_moved_on(self):
        waiting = self.ticket()
        services.change_ticket_priority(waiting.pk, 1, self.nurse, 'Pain')
        assessed = self.ticket('IN_SERVICE')
        self.assess(assessed, priority='2')
        self.assertEqual(
            services.undo_latest_priority_change(
                self.triage.pk, self.manager), waiting)
        waiting.refresh_from_db()
        self.assertEqual(
            (waiting.priority, waiting.priority_set_by), (0, None))
        assessed.refresh_from_db()
        self.assertEqual(assessed.priority, 2)
        with self.assertRaises(ValueError):
            services.undo_latest_priority_change(
                self.triage.pk, self.manager)

    def test_undo_is_last_in_first_out_and_credits_the_right_person(self):
        ticket = self.ticket()
        services.change_ticket_priority(ticket.pk, 1, self.nurse, 'a')
        services.change_ticket_priority(ticket.pk, 2, self.nurse2, 'b')
        for expected in [(1, self.nurse), (0, None)]:
            services.undo_latest_priority_change(
                self.triage.pk, self.manager)
            ticket.refresh_from_db()
            self.assertEqual(
                (ticket.priority, ticket.priority_set_by), expected)

    def test_justification_is_kept_when_priority_is_unchanged(self):
        ticket = self.ticket('IN_SERVICE')
        self.assess(ticket)
        self.assertEqual(
            TriageAssessment.objects.get().priority_justification,
            'Stable and alert')

    def test_impossible_vital_signs_are_rejected(self):
        ticket = self.ticket('IN_SERVICE')
        for field, value in [
            ('temperature_c', '99.9'), ('oxygen_saturation', '101'),
            ('pulse_bpm', '900'), ('weight_kg', '0'),
        ]:
            with self.subTest(field=field):
                self.assertContains(
                    self.assess(ticket, **{field: value}),
                    'Enter a value between')
        self.assess(ticket, temperature_c='39.5', oxygen_saturation='100')
        self.assertTrue(TriageAssessment.objects.get().is_completed)

    def test_every_home_page_link_works_for_every_role(self):
        for user in (self.receptionist, self.manager, self.nurse,
                     self.doctor, self.lab, self.admin, self.cashier):
            self.client.force_login(user)
            home = self.client.get('/', follow=True)
            self.assertEqual(home.status_code, 200)
            for link in {
                part.split('"')[0]
                for part in home.content.decode().split('href="')[1:]
            } - {'/admin/'}:
                if link.startswith('/static/'):
                    continue
                with self.subTest(user=user.username, link=link):
                    self.assertEqual(
                        self.client.get(link).status_code, 200)

    def test_clinical_admin_search_works(self):
        self.client.force_login(
            User.objects.create_superuser('root', password='test-pass'))
        for model in ('triageassessment', 'consultation'):
            self.assertEqual(
                self.client.get(
                    f'/admin/clinical/{model}/?q=jane').status_code, 200)


@override_settings(
    QUEUE_WAITING_WARNING_MINUTES=60, QUEUE_CALLED_WARNING_MINUTES=10,
)
class DelayWarningTests(QueueTestCase):

    def aged(self, status, minutes, department=None, **kwargs):
        ticket = self.ticket(status, department, **kwargs)
        then = timezone.now() - timedelta(minutes=minutes)
        QueueTicket.objects.filter(pk=ticket.pk).update(
            created_at=then,
            called_at=None if status == 'WAITING' else then)
        return ticket

    def queue_page(self, user, department=None):
        self.client.force_login(user)
        url = reverse('queues:dashboard')
        if department:
            url += f'?department={department.pk}'
        return self.client.get(url)

    def test_only_tickets_past_their_limit_are_delayed(self):
        for status, minutes, expected in [
            ('WAITING', 59, 0), ('WAITING', 61, 1),
            ('CALLED', 9, 0), ('CALLED', 11, 1),
            ('IN_SERVICE', 999, 0), ('COMPLETED', 999, 0),
            ('CANCELLED', 999, 0),
        ]:
            with self.subTest(status=status, minutes=minutes):
                ticket = self.aged(status, minutes)
                page = self.queue_page(self.nurse)
                self.assertContains(page, 'Delayed: ', count=expected)
                self.assertContains(
                    page, '1 delayed ticket in', count=expected)
                QueueTicket.objects.filter(pk=ticket.pk).delete()

    def test_limits_come_from_settings(self):
        self.aged('WAITING', 61)
        self.aged('CALLED', 11)
        for waiting, called, expected in [
            (60, 10, 2), (90, 10, 1), (90, 20, 0), (0, 10, 1), (0, 0, 0),
        ]:
            with self.subTest(waiting=waiting, called=called):
                with override_settings(
                    QUEUE_WAITING_WARNING_MINUTES=waiting,
                    QUEUE_CALLED_WARNING_MINUTES=called,
                ):
                    self.assertContains(
                        self.queue_page(self.nurse), 'Delayed: ',
                        count=expected)

    def test_staff_see_warnings_where_they_work(self):
        self.aged('CALLED', 30)
        self.aged('WAITING', 90, self.opd)
        for user, department in [
            (self.manager, None), (self.nurse, None),
            (self.receptionist, None), (self.doctor, None),
            (self.admin, self.triage), (self.admin, self.opd),
        ]:
            self.assertContains(
                self.queue_page(user, department), '1 delayed ticket in')
        for user, name in [
            (self.nurse, 'clinical:triage_dashboard'),
            (self.doctor, 'clinical:consultation_dashboard'),
        ]:
            self.client.force_login(user)
            page = self.client.get(reverse(name))
            self.assertContains(page, '1 delayed ticket in')
            self.assertContains(page, 'Delayed: ', count=1)
        for user in (self.manager, self.nurse, self.doctor):
            self.client.force_login(user)
            stats = self.client.get(
                reverse('staff_dashboard')).context['stats']
            self.assertIn(
                ('Delayed Patients', '1'),
                [(s['label'], s['value']) for s in stats])
        self.client.force_login(self.cashier)
        self.assertEqual(
            self.client.get(reverse('queues:dashboard')).status_code, 403)

    def test_warnings_change_neither_tickets_nor_their_order(self):
        old = self.aged('WAITING', 500, self.opd)
        older = self.aged('WAITING', 600, self.opd)
        urgent = self.ticket(department=self.opd, priority=2)
        self.aged('CALLED', 500, self.opd)
        before = list(QueueTicket.objects.order_by('pk').values())
        page = self.queue_page(self.doctor)
        self.assertEqual(
            [t.pk for t in page.context['waiting_tickets']],
            [urgent.pk, older.pk, old.pk])
        self.client.get(reverse('clinical:consultation_dashboard'))
        self.client.get(reverse('staff_dashboard'))
        self.assertEqual(
            list(QueueTicket.objects.order_by('pk').values()), before)
        self.assertFalse(QueueEvent.objects.exists())
        for expected in (urgent, older, old):
            called = services.call_next_ticket(self.opd.pk, self.doctor)
            self.assertEqual(called.pk, expected.pk)
