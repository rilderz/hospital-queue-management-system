from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from clinical.models import Consultation, TriageAssessment
from patients.models import Patient, Visit
from queues.models import Department, QueueTicket

from .models import User


@override_settings(LOGIN_FAILURE_LIMIT=3, LOGIN_LOCKOUT_MINUTES=15)
class SignInTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        for name in ('nurse', 'other'):
            setattr(cls, name, User.objects.create_user(
                name, password='test-pass', role='NURSE'))
        cls.boss = User.objects.create_superuser('boss', password='test-pass')

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def sign_in(self, username, password, page='staff_login', **extra):
        response = self.client.post(
            reverse(page), {'username': username, 'password': password},
            **extra)
        signed_in = '_auth_user_id' in self.client.session
        self.client.logout()
        return signed_in, response

    def test_repeated_failures_lock_that_username_on_that_computer(self):
        for page in ('staff_login', 'admin:login'):
            with self.subTest(page=page):
                cache.clear()
                with self.assertLogs('hospital.security', 'WARNING') as log:
                    for _ in range(3):
                        self.assertFalse(
                            self.sign_in('boss', 'wrong', page)[0])
                self.assertNotIn('wrong', log.output[0])
                signed_in, response = self.sign_in('BOSS', 'test-pass', page)
                self.assertFalse(signed_in)
                self.assertContains(response, 'Too many failed sign-in')
                self.assertFalse(self.sign_in('boss', 'test-pass', page)[0])
                # Colleagues, and the same person elsewhere, can sign in.
                self.assertTrue(self.sign_in('nurse', 'test-pass')[0])
                self.assertTrue(self.sign_in(
                    'boss', 'test-pass', page, REMOTE_ADDR='10.0.0.9')[0])
                cache.clear()  # As when the lockout ends.
                self.assertTrue(self.sign_in('boss', 'test-pass', page)[0])

    def test_success_clears_earlier_failures(self):
        for _ in range(2):
            for _ in range(2):
                self.sign_in('nurse', 'wrong')
            self.assertTrue(self.sign_in('nurse', 'test-pass')[0])

    def test_signed_in_pages_are_not_kept_by_the_browser(self):
        self.client.force_login(self.nurse)
        for name in ('staff_dashboard', 'patient_list'):
            self.assertIn(
                'no-store', self.client.get(reverse(name))['Cache-Control'])

    def test_sessions_end_when_idle_or_the_browser_closes(self):
        with self.settings(SESSION_COOKIE_AGE=1800):
            self.client.force_login(self.nurse)
            self.client.get(reverse('staff_dashboard'))
            self.assertLessEqual(
                self.client.session.get_expiry_age(), 1800)
        response = self.client.get(reverse('staff_dashboard'))
        self.assertEqual(response.cookies['sessionid']['max-age'], '')
        self.assertTrue(response.cookies['sessionid']['httponly'])

    def test_deactivated_staff_lose_access_at_once(self):
        self.client.force_login(self.nurse)
        User.objects.filter(pk=self.nurse.pk).update(is_active=False)
        self.assertEqual(
            self.client.get(reverse('patient_list')).status_code, 302)


class AdminSiteTests(TestCase):
    """Records with their own pages cannot be altered in Django admin."""

    def test_records_are_read_only(self):
        boss = User.objects.create_superuser('boss', password='test-pass')
        nurse = User.objects.create_user('nurse', role='NURSE')
        visit = Visit.objects.create(patient=Patient.objects.create(
            first_name='Jane', last_name='Doe',
            date_of_birth='1990-01-01', gender='F'))
        records = [
            TriageAssessment.objects.create(
                visit=visit, chief_complaint='Cough'),
            Consultation.objects.create(visit=visit, diagnosis='Malaria'),
            QueueTicket.objects.create(
                visit=visit, department=Department.objects.create(
                    code='OPD', name='Outpatient')),
        ]
        self.client.force_login(boss)
        for record in records:
            name = f'admin:{record._meta.app_label}_{record._meta.model_name}'
            with self.subTest(name=name):
                page = reverse(f'{name}_change', args=[record.pk])
                self.assertEqual(self.client.get(page).status_code, 200)
                for url in (page, reverse(f'{name}_add'), reverse(
                        f'{name}_delete', args=[record.pk])):
                    self.assertEqual(
                        self.client.post(url, {'post': 'yes'}).status_code,
                        403)
        # Staff accounts can be edited but not deleted.
        self.assertEqual(self.client.get(reverse(
            'admin:accounts_user_change', args=[nurse.pk],
        )).status_code, 200)
        self.assertEqual(self.client.post(reverse(
            'admin:accounts_user_delete', args=[nurse.pk],
        ), {'post': 'yes'}).status_code, 403)
