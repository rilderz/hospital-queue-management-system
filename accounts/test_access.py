import io
import re
from unittest.mock import patch

from django.contrib.staticfiles import finders
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from audit.models import ActivityLog
from billing.models import Bill
from patients.models import Patient, Visit
from queues import services as queues
from queues.models import Department, QueueTicket

from .models import User


PASSWORD = 'Correct-horse-9'


class StaffAccessTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.departments = {
            code: Department.objects.create(code=code, name=code.title())
            for code in ('TRIAGE', 'OPD', 'LAB', 'PHARM')
        }
        cls.root = User.objects.create_superuser('root', password=PASSWORD)
        cls.nurse = User.objects.create_user(
            'nurse', password=PASSWORD, role='NURSE',
            assigned_department=cls.departments['TRIAGE'])
        cls.cashier = User.objects.create_user(
            'cashier', password=PASSWORD, role='CASHIER')

    def setUp(self):
        cache.clear()

    def sign_in(self, username='cashier', password=PASSWORD, **data):
        return self.client.post(reverse('staff_login'), {
            'username': username, 'password': password, **data})

    def actions(self):
        return list(ActivityLog.objects.order_by('id').values_list(
            'action', 'subject'))

    # Signing in ----------------------------------------------

    def test_sign_in_returns_to_the_requested_page(self):
        wanted = reverse('billing:bill_list') + '?status=PAID'
        login_page = self.client.get(wanted, follow=True)
        target = login_page.context['next']
        self.assertEqual(target, wanted)
        self.assertRedirects(self.sign_in(next=target), wanted)

    def test_sign_in_never_leaves_the_site(self):
        for target in ('https://evil.example/', '//evil.example',
                       'javascript:alert(1)', ''):
            with self.subTest(target=target):
                self.assertRedirects(
                    self.sign_in(next=target), reverse('staff_dashboard'))
                self.client.logout()

    def test_expired_button_press_ends_at_the_home_page(self):
        self.client.force_login(self.nurse)
        response = self.client.get(
            reverse('queues:call_next'),
            headers={'referer': 'http://testserver/accounts/login/'})
        self.assertRedirects(response, reverse('staff_dashboard'))
        self.assertEqual(
            self.client.get(reverse('queues:call_next')).status_code, 405)

    def test_sign_ins_are_recorded_without_passwords(self):
        self.sign_in(password='wrong-secret')
        self.sign_in(username='my-typed-password', password='x')
        self.sign_in()
        self.client.post(reverse('staff_logout'))
        self.assertEqual(self.actions(), [
            ('SIGN_IN_FAILED', 'cashier'),
            ('SIGN_IN_FAILED', 'Unknown username'),
            ('SIGNED_IN', 'cashier'), ('SIGNED_OUT', 'cashier'),
        ])
        self.assertNotIn('secret', str(ActivityLog.objects.values()))

    @override_settings(LOGIN_FAILURE_LIMIT=2)
    def test_locking_is_recorded_once(self):
        for _ in range(4):
            self.sign_in(password='wrong')
        self.assertEqual([a for a, _ in self.actions()], [
            'SIGN_IN_FAILED', 'SIGN_IN_FAILED', 'SIGN_IN_LOCKED'])

    def test_staff_change_their_own_password(self):
        self.client.force_login(self.nurse)
        url = reverse('change_password')
        self.assertContains(self.client.get(reverse('staff_dashboard')), url)

        def change(old, new, again=None):
            return self.client.post(url, {
                'old_password': old, 'new_password1': new,
                'new_password2': again or new})

        for attempt in [
            ('wrong', 'Another-good-1'), (PASSWORD, 'short'),
            (PASSWORD, 'Another-good-1', 'Different-1'),
        ]:
            self.assertEqual(change(*attempt).status_code, 200)
        self.nurse.refresh_from_db()
        self.assertTrue(self.nurse.check_password(PASSWORD))

        self.assertRedirects(
            change(PASSWORD, 'Another-good-1'), reverse('staff_dashboard'))
        self.nurse.refresh_from_db()
        self.assertTrue(self.nurse.check_password('Another-good-1'))
        self.assertIn(('PASSWORD_CHANGED', 'nurse'), self.actions())
        self.client.logout()
        self.assertEqual(
            self.client.get(url).status_code, 302)

    # Accounts and departments --------------------------------

    def test_superusers_are_administrators(self):
        self.assertEqual(self.root.role, 'ADMIN')
        self.client.force_login(self.root)
        for page in ('billing:dashboard', 'reports:index'):
            self.assertEqual(
                self.client.get(reverse(page)).status_code, 200)

    def test_role_and_department_must_agree(self):
        for role, code, allowed in [
            ('LABORATORY', 'TRIAGE', False), ('LABORATORY', 'LAB', True),
            ('PHARMACIST', 'OPD', False), ('PHARMACIST', 'PHARM', True),
            ('NURSE', 'LAB', False), ('DOCTOR', 'PHARM', False),
            ('NURSE', 'OPD', True), ('DOCTOR', 'TRIAGE', True),
            ('RECEPTIONIST', 'OPD', True), ('NURSE', None, True),
        ]:
            with self.subTest(role=role, code=code):
                user = User(
                    username='new', role=role,
                    assigned_department=self.departments.get(code))
                if allowed:
                    user.clean()
                else:
                    self.assertRaises(ValidationError, user.clean)

    def test_admin_site_explains_and_records_staff_changes(self):
        self.client.force_login(self.root)
        response = self.client.post(reverse('admin:accounts_user_add'), {
            'username': 'newnurse', 'password1': PASSWORD,
            'password2': PASSWORD, 'usable_password': 'true',
            'role': 'NURSE', 'assigned_department': '',
        }, follow=True)
        self.assertContains(response, 'has no assigned department')
        entry = ActivityLog.objects.filter(action='ADMINISTRATION').get()
        self.assertIn('Role: Triage Nurse', entry.summary)
        self.assertNotIn(PASSWORD, str(ActivityLog.objects.values()))

        user = User.objects.get(username='newnurse')
        self.client.post(
            reverse('admin:auth_user_password_change', args=[user.pk]),
            {'password1': 'Third-good-pass1',
             'password2': 'Third-good-pass1', 'usable_password': 'true'})
        self.assertEqual(
            ActivityLog.objects.first().summary,
            'Password set by an administrator')

    def test_department_codes_are_fixed(self):
        self.client.force_login(self.root)
        triage = self.departments['TRIAGE']
        url = reverse('admin:queues_department_change', args=[triage.pk])
        self.client.post(url, {
            'code': 'OTHER', 'name': 'Triage Desk', 'description': '',
            'is_active': 'on'})
        triage.refresh_from_db()
        self.assertEqual((triage.code, triage.name),
                         ('TRIAGE', 'Triage Desk'))
        self.assertIn(
            'Triage \u2192 Triage Desk', ActivityLog.objects.first().summary)
        self.assertEqual(self.client.get(reverse(
            'admin:queues_department_delete', args=[triage.pk]
        )).status_code, 403)

        QueueTicket.objects.create(department=triage, visit=self.visit())
        response = self.client.post(url, {
            'name': 'Triage Desk', 'description': ''})
        self.assertContains(response, 'still has patients in its queue')
        triage.refresh_from_db()
        self.assertTrue(triage.is_active)

    def test_a_department_can_be_added_inactive(self):
        self.client.force_login(self.root)
        self.assertEqual(self.client.post(
            reverse('admin:queues_department_add'),
            {'code': 'XRAY', 'name': 'X-Ray', 'description': ''},
        ).status_code, 302)
        self.assertFalse(Department.objects.get(code='XRAY').is_active)

    def visit(self):
        return Visit.objects.create(patient=Patient.objects.create(
            first_name='Jane', last_name='Doe', gender='F',
            date_of_birth='1990-01-01'))

    def test_only_clinical_staff_start_clinical_service(self):
        ticket = QueueTicket.objects.create(
            department=self.departments['TRIAGE'], visit=self.visit(),
            status='CALLED')
        technician = User.objects.create_user(
            'tech', role='LABORATORY',
            assigned_department=self.departments['TRIAGE'])
        with self.assertRaises(PermissionError):
            queues.start_service(ticket.pk, technician)
        queues.start_service(ticket.pk, self.nurse)

    # Unusable requests ---------------------------------------

    def test_null_characters_are_refused_politely(self):
        self.client.force_login(self.root)
        for page in ('patient_list', 'billing:bill_list',
                     'billing:patient_search', 'billing:payment_list',
                     'billing:service_list', 'pharmacy:price_list'):
            with self.subTest(page=page):
                response = self.client.get(reverse(page) + '?q=%00')
                self.assertContains(
                    response, 'could not be read', status_code=400)
        ticket = QueueTicket.objects.create(
            department=self.departments['TRIAGE'], visit=self.visit())
        response = self.client.post(
            reverse('queues:cancel_ticket', args=[ticket.pk]),
            {'confirmed': 'yes', 'reason': 'a\0b'})
        self.assertEqual(response.status_code, 400)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, 'WAITING')

    def test_malformed_department_is_explained(self):
        self.client.force_login(self.nurse)
        for action in ('queues:call_next', 'queues:undo_priority'):
            for value in ('abc', '', '1&x=2'):
                response = self.client.post(
                    reverse(action), {'department_id': value}, follow=True)
                self.assertContains(response, 'Please select a department')
                self.assertNotContains(response, 'expected a number')

    def test_error_pages_are_understandable(self):
        self.client.force_login(self.nurse)
        self.assertContains(
            self.client.get(reverse('billing:dashboard')),
            'You are not authorized to access billing', status_code=403)
        self.assertContains(
            self.client.get('/nothing-here/'), 'Page not found',
            status_code=404)
        self.client.raise_request_exception = False
        with patch('accounts.views.get_dashboard', side_effect=Exception):
            self.assertContains(
                self.client.get(reverse('staff_dashboard')),
                'Something went wrong', status_code=500)

    def test_pages_need_nothing_from_the_internet(self):
        self.client.force_login(self.root)
        for page in ('staff_dashboard', 'patient_list', 'queues:dashboard',
                     'billing:dashboard', 'change_password'):
            response = self.client.get(reverse(page))
            self.assertNotContains(response, 'https://')
            for name in re.findall(r'"/static/([^"]+)"',
                                   response.content.decode()):
                self.assertTrue(finders.find(name), name)


class DemoDataTests(TestCase):

    def seed(self, **options):
        stdout = io.StringIO()
        call_command('seed_demo', stdout=stdout, **options)
        return stdout.getvalue()

    def test_refuses_any_other_database(self):
        with self.assertRaisesMessage(
            CommandError, 'not a demonstration database',
        ):
            self.seed()
        self.assertFalse(User.objects.exists())

    @override_settings(IS_DEMO=True)
    def test_refuses_a_database_in_use(self):
        User.objects.create_user('someone')
        with self.assertRaisesMessage(CommandError, 'already holds records'):
            self.seed()
        self.assertEqual(User.objects.count(), 1)

    @override_settings(IS_DEMO=True)
    def test_every_role_gets_an_account_and_something_to_show(self):
        output = self.seed(password=PASSWORD)
        self.assertIn(PASSWORD, output)
        self.assertEqual(
            set(User.objects.values_list('role', flat=True)),
            set(User.Role.values))
        for user in User.objects.all():
            user.clean()
            with self.subTest(user=user.username):
                self.assertTrue(
                    self.client.login(
                        username=user.username, password=PASSWORD))
                self.assertEqual(self.client.get(
                    reverse('staff_dashboard')).status_code, 200)
        self.assertEqual(
            set(QueueTicket.objects.values_list('status', flat=True)),
            {'WAITING', 'IN_SERVICE', 'COMPLETED', 'CANCELLED'})
        self.assertEqual(Bill.objects.get().status, 'PARTIALLY_PAID')
