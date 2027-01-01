from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from clinical.models import Consultation
from emergency.services import close_case, open_emergency_case
from patients.models import Patient, Visit
from queues.models import Department, QueueTicket
from queues.services import complete_service

from . import services
from .models import LabRequest


class LaboratoryTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.triage = Department.objects.create(code='TRIAGE', name='Triage')
        cls.opd = Department.objects.create(code='OPD', name='Outpatient')
        for name, role, department in [
            ('receptionist', 'RECEPTIONIST', cls.opd),
            ('nurse', 'NURSE', cls.triage),
            ('doctor', 'DOCTOR', cls.opd),
            ('other_doctor', 'DOCTOR', cls.triage),
            ('lab', 'LABORATORY', None),
            ('admin', 'ADMIN', None),
        ]:
            setattr(cls, name, User.objects.create_user(
                name, password='test-pass', role=role,
                assigned_department=department,
            ))
        cls.patient = cls.make_patient('Jane')

    @staticmethod
    def make_patient(name):
        return Patient.objects.create(
            first_name=name, last_name='Doe',
            date_of_birth='1990-01-01', gender='F',
        )

    def setUp(self):
        self.visit = Visit.objects.create(patient=self.patient)
        self.ticket = QueueTicket.objects.create(
            visit=self.visit, department=self.opd, status='IN_SERVICE',
        )

    def make_request(self, name='Full blood count'):
        return services.request_test(self.visit.pk, name, '', self.doctor)

    def close_visit(self):
        Consultation.objects.create(
            visit=self.visit, doctor=self.doctor, diagnosis='Malaria'
        )
        complete_service(self.ticket.pk, self.doctor)

    def test_request_to_result_through_the_pages(self):
        consultation = reverse('clinical:consultation', args=[self.ticket.pk])
        request_page = reverse(
            'laboratory:request_test', args=[self.visit.pk])
        self.client.force_login(self.doctor)
        response = self.client.post(
            consultation, {'history': 'Fever', 'action': 'request_lab'}
        )
        self.assertRedirects(response, request_page)
        self.assertEqual(self.visit.consultation.history, 'Fever')
        response = self.client.post(request_page, {
            'test_name': 'Malaria smear', 'clinical_reason': 'High fever',
        }, follow=True)
        self.assertContains(response, 'Malaria smear requested')
        self.assertContains(response, consultation)
        lab = LabRequest.objects.get()
        self.assertEqual(
            (lab.status, lab.requested_by, lab.visit),
            ('PENDING', self.doctor, self.visit),
        )

        detail = reverse('laboratory:detail', args=[lab.pk])
        self.client.force_login(self.lab)
        self.assertContains(
            self.client.get(reverse('laboratory:dashboard')), 'Malaria smear')
        self.assertRedirects(
            self.client.post(reverse('laboratory:start', args=[lab.pk])),
            detail,
        )
        lab.refresh_from_db()
        self.assertEqual(lab.status, 'IN_PROGRESS')
        self.assertContains(
            self.client.post(detail, {'result': '  '}),
            'This field is required',
        )
        self.client.post(detail, {'result': 'Parasites seen'})
        lab.refresh_from_db()
        self.assertEqual(
            (lab.status, lab.started_by, lab.completed_by),
            ('COMPLETED', self.lab, self.lab),
        )
        self.assertIsNotNone(lab.completed_at)

        self.client.force_login(self.doctor)
        for page in (consultation, detail):
            self.assertContains(self.client.get(page), 'Parasites seen')
        self.assertContains(
            self.client.get(reverse('laboratory:my_requests')), 'View Result')

    def test_status_cannot_skip_or_repeat_steps(self):
        lab = self.make_request()
        with self.assertRaises(ValueError):
            services.record_result(lab.pk, 'Early', self.lab)
        services.start_test(lab.pk, self.lab)
        with self.assertRaises(ValueError):
            services.start_test(lab.pk, self.lab)
        services.record_result(lab.pk, 'First', self.lab)
        with self.assertRaises(ValueError):
            services.record_result(lab.pk, 'Second', self.lab)
        lab.refresh_from_db()
        self.assertEqual(lab.result, 'First')

    def test_requests_need_an_active_consultation(self):
        for status in ('WAITING', 'CALLED', 'COMPLETED', 'CANCELLED'):
            QueueTicket.objects.update(status=status)
            with self.subTest(status=status), self.assertRaises(ValueError):
                self.make_request()

    def test_form_does_not_open_for_a_finished_visit(self):
        page = reverse('laboratory:request_test', args=[self.visit.pk])
        self.client.force_login(self.doctor)
        self.assertEqual(self.client.get(page).status_code, 200)
        QueueTicket.objects.update(status='COMPLETED')
        response = self.client.get(page, follow=True)
        self.assertRedirects(
            response, reverse('patient_detail', args=[self.patient.pk]))
        self.assertContains(response, 'only while the patient is in an OPD')

    def test_doctor_outside_opd_cannot_request_for_opd_patient(self):
        with self.assertRaises(ValueError):
            services.request_test(
                self.visit.pk, 'X-ray', '', self.other_doctor)

    def test_result_can_arrive_after_the_visit_closes(self):
        lab = self.make_request()
        self.close_visit()
        services.start_test(lab.pk, self.lab)
        services.record_result(lab.pk, 'Late result', self.lab)
        self.client.force_login(self.doctor)
        self.assertContains(
            self.client.get(
                reverse('clinical:consultation', args=[self.ticket.pk])),
            'Late result',
        )
        with self.assertRaises(ValueError):
            self.make_request()

        # A later visit links back to the earlier investigation.
        later = QueueTicket.objects.create(
            visit=Visit.objects.create(patient=self.patient),
            department=self.opd, status='IN_SERVICE',
        )
        self.assertContains(
            self.client.get(
                reverse('clinical:consultation', args=[later.pk])),
            reverse('laboratory:detail', args=[lab.pk]),
        )

    def test_emergency_requests_come_first(self):
        routine = self.make_request()
        case = open_emergency_case(
            self.make_patient('Ann').pk, 'Collapse', self.nurse)
        urgent = services.request_test(
            case.visit_id, 'Blood gas', '', self.other_doctor)
        self.client.force_login(self.lab)
        response = self.client.get(reverse('laboratory:dashboard'))
        self.assertEqual(
            list(response.context['pending']), [urgent, routine])
        self.client.force_login(self.nurse)
        self.assertContains(
            self.client.get(reverse('emergency:detail', args=[case.pk])),
            'Blood gas',
        )
        close_case(case.pk, 'ADMITTED', 'Ward', self.doctor)
        with self.assertRaises(ValueError):
            services.request_test(case.visit_id, 'More', '', self.doctor)

    def test_permissions(self):
        lab = self.make_request()
        detail = reverse('laboratory:detail', args=[lab.pk])
        start = reverse('laboratory:start', args=[lab.pk])
        pages = [
            reverse('laboratory:dashboard'), detail,
            reverse('laboratory:request_test', args=[self.visit.pk]),
            reverse('laboratory:my_requests'),
        ]
        for user, expected in [
            (self.lab, [200, 200, 403, 403]),
            (self.admin, [200, 200, 403, 403]),
            (self.doctor, [403, 200, 200, 200]),
            (self.nurse, [403] * 4),
            (self.receptionist, [403] * 4),
        ]:
            self.client.force_login(user)
            with self.subTest(user=user.username):
                self.assertEqual(
                    [self.client.get(p).status_code for p in pages], expected)
                if user != self.lab:
                    self.assertEqual(self.client.post(start).status_code, 403)
                    self.assertEqual(
                        self.client.post(
                            detail, {'result': 'x'}).status_code, 403)
        lab.refresh_from_db()
        self.assertEqual(lab.status, 'PENDING')
        with self.assertRaises(PermissionError):
            services.start_test(lab.pk, self.doctor)
        with self.assertRaises(PermissionError):
            services.request_test(self.visit.pk, 'X', '', self.lab)

    def test_home_page_links_reach_working_pages(self):
        for user, name in [
            (self.lab, 'dashboard'), (self.admin, 'dashboard'),
            (self.doctor, 'my_requests'),
        ]:
            self.client.force_login(user)
            link = reverse(f'laboratory:{name}')
            self.assertContains(
                self.client.get(reverse('staff_dashboard')), link)
            self.assertEqual(self.client.get(link).status_code, 200)

    def test_requesting_doctor_can_cancel_a_pending_request(self):
        lab = self.make_request()
        url = reverse('laboratory:cancel', args=[lab.pk])
        detail = reverse('laboratory:detail', args=[lab.pk])
        self.client.force_login(self.other_doctor)
        self.assertNotContains(self.client.get(detail), url)
        self.client.post(url)
        lab.refresh_from_db()
        self.assertEqual(lab.status, 'PENDING')
        self.client.force_login(self.doctor)
        page = self.client.get(detail)
        self.assertContains(page, url)
        self.assertContains(page, 'CANCEL this laboratory request?')
        for data, message in [
            ({'reason': 'Wrong test'}, 'Confirm the cancellation'),
            ({'confirmed': 'yes', 'reason': ' '}, 'A reason is required'),
        ]:
            self.assertContains(
                self.client.post(url, data, follow=True), message)
            lab.refresh_from_db()
            self.assertEqual(lab.status, 'PENDING')
        data = {'confirmed': 'yes', 'reason': 'Wrong test'}
        page = self.client.post(url, data, follow=True)
        self.assertContains(
            page, f'Laboratory request {lab.request_number} has been '
            f'cancelled.')
        self.assertContains(page, 'Reason: Wrong test')
        lab.refresh_from_db()
        self.assertEqual(
            (lab.status, lab.cancellation_reason, lab.cancelled_by),
            ('CANCELLED', 'Wrong test', self.doctor))
        self.assertIsNotNone(lab.cancelled_at)
        # A second attempt is refused and the first record is kept.
        self.assertContains(
            self.client.post(url, {**data, 'reason': 'Again'}, follow=True),
            'This laboratory request has already been cancelled.')
        cancelled_at = lab.cancelled_at
        lab.refresh_from_db()
        self.assertEqual(
            (lab.cancellation_reason, lab.cancelled_at),
            ('Wrong test', cancelled_at))
        self.assertContains(
            self.client.get(reverse(
                'patient_history', args=[self.patient.pk])),
            'Reason: Wrong test')
        with self.assertRaises(ValueError):
            services.start_test(lab.pk, self.lab)
        started = self.make_request()
        services.start_test(started.pk, self.lab)
        with self.assertRaises(ValueError):
            services.cancel_request(started.pk, 'Late', self.doctor)
        services.record_result(started.pk, 'Normal', self.lab)
        with self.assertRaisesMessage(
                ValueError, 'cannot be cancelled because it is completed'):
            services.cancel_request(started.pk, 'Late', self.doctor)
        for user in (self.nurse, self.lab, self.admin, self.receptionist):
            with self.assertRaises(PermissionError):
                services.cancel_request(
                    self.make_request().pk, 'Left', user)
