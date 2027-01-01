import re

from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import User
from emergency.services import open_emergency_case
from patients.models import Patient, Visit
from queues.models import Department, QueueTicket

LINK = re.compile(
    r'<a class="app-link dropdown-item" href="([^"]+)"'
    r'(?: aria-current="(\w+)")?>.*?</svg>\s*([\w ]+?)\s*</a>', re.S)
COMMON = {'Dashboard', 'Change Password'}


class NavigationTests(TestCase):
    """The account menu shared by every signed-in page."""

    @classmethod
    def setUpTestData(cls):
        triage = Department.objects.create(code='TRIAGE', name='Triage')
        opd = Department.objects.create(code='OPD', name='Outpatient')
        cls.staff = {}
        for role, department in [
            ('ADMIN', None), ('RECEPTIONIST', opd), ('NURSE', triage),
            ('DOCTOR', opd), ('LABORATORY', None), ('PHARMACIST', None),
            ('CASHIER', None), ('QUEUE_MANAGER', triage), ('AUDITOR', None),
        ]:
            cls.staff[role] = User.objects.create_user(
                role.lower(), password='test-pass', role=role,
                assigned_department=department,
                first_name='Jane', last_name='Doe')

    def menu(self, url):
        """The links in the top bar, leaving out the dashboard's side menu."""

        page = self.client.get(url)
        self.assertEqual(page.status_code, 200, url)
        html = page.content.decode()
        return LINK.findall(html[html.index('<nav'):html.index('</nav>')])

    def test_each_role_sees_only_its_own_links(self):
        for role, expected in {
            'ADMIN': {'Patient Records', 'Queue Management', 'Emergency',
                      'Laboratory', 'Pharmacy', 'Billing', 'Reports',
                      'Audit Trail'},
            'RECEPTIONIST': {'Patient Records', 'Queue Management'},
            'NURSE': {'Patient Records', 'Queue Management', 'Triage',
                      'Emergency'},
            'DOCTOR': {'Patient Records', 'Queue Management',
                       'Consultations', 'Emergency', 'Lab Results'},
            'LABORATORY': {'Laboratory'},
            'PHARMACIST': {'Pharmacy'},
            'CASHIER': {'Billing'},
            'QUEUE_MANAGER': {'Patient Records', 'Queue Management'},
            'AUDITOR': {'Reports', 'Audit Trail'},
        }.items():
            self.client.force_login(self.staff[role])
            for page in ('staff_dashboard', 'change_password'):
                with self.subTest(role=role, page=page):
                    links = self.menu(reverse(page))
                    self.assertEqual(
                        {label for _, _, label in links}, expected | COMMON)
                    self.assertEqual(len(links), len(expected | COMMON))

    def test_one_link_marks_the_current_page(self):
        for role, path, label, mark in [
            ('ADMIN', '/accounts/dashboard/', 'Dashboard', 'page'),
            ('ADMIN', '/patients/', 'Patient Records', 'page'),
            ('ADMIN', '/patients/register/', 'Patient Records', 'true'),
            ('ADMIN', '/queues/', 'Queue Management', 'page'),
            ('ADMIN', '/accounts/password/', 'Change Password', 'page'),
            # An address that also contains "/patients/".
            ('ADMIN', '/billing/patients/', 'Billing', 'true'),
            ('ADMIN', '/reports/financial/', 'Reports', 'true'),
            ('ADMIN', '/reports/audit-trail/queue/', 'Audit Trail', 'true'),
            ('NURSE', '/clinical/triage/', 'Triage', 'page'),
            ('DOCTOR', '/clinical/consultations/', 'Consultations', 'page'),
            ('DOCTOR', '/laboratory/my-requests/', 'Lab Results', 'page'),
        ]:
            with self.subTest(path=path):
                self.client.force_login(self.staff[role])
                self.assertEqual(
                    [(text, current) for _, current, text in self.menu(path)
                     if current], [(label, mark)])

    def test_pages_without_a_link_of_their_own_are_marked(self):
        patient = Patient.objects.create(
            first_name='Jane', last_name='Doe', gender='F',
            date_of_birth='1990-01-01')
        visit = Visit.objects.create(patient=patient)
        QueueTicket.objects.create(
            visit=visit, department=Department.objects.get(code='OPD'),
            status='IN_SERVICE')
        emergency = open_emergency_case(
            Patient.objects.create(
                first_name='Paul', last_name='Doe', gender='M',
                date_of_birth='1990-01-01').pk,
            'Burn', self.staff['NURSE'])
        other = User.objects.create_user(
            'other', role='DOCTOR', assigned_department=None)

        for user, page, pk, label in [
            (self.staff['DOCTOR'], 'pharmacy:prescribe', visit.pk,
             'Consultations'),
            (other, 'pharmacy:prescribe', emergency.visit_id, 'Emergency'),
            (self.staff['CASHIER'], 'pharmacy:price_list', None, 'Billing'),
            (self.staff['ADMIN'], 'pharmacy:price_list', None, 'Pharmacy'),
            (self.staff['RECEPTIONIST'], 'emergency:register', patient.pk,
             'Patient Records'),
        ]:
            with self.subTest(user=user.username, page=page):
                self.client.force_login(user)
                links = self.menu(reverse(page, args=[pk] if pk else []))
                self.assertEqual(
                    [text for _, current, text in links if current], [label])

    def test_bar_names_the_member_of_staff(self):
        self.client.force_login(self.staff['NURSE'])
        for page in ('staff_dashboard', 'patient_list'):
            response = self.client.get(reverse(page))
            self.assertContains(
                response, '<span class="app-name">Jane Doe</span>', html=True)
            self.assertContains(
                response, '<span class="app-role">Triage Nurse</span>',
                html=True)
            self.assertContains(response, 'class="app-nav"', count=1)

    def test_logout_is_a_protected_form(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.staff['NURSE'])
        url = reverse('staff_logout')
        html = client.get(reverse('patient_list')).content.decode()
        self.assertNotIn(f'href="{url}"', html)
        form = html.split(f'<form method="post" action="{url}">')[1]
        token = re.search(
            r'name="csrfmiddlewaretoken" value="(\w+)"',
            form.split('</form>')[0])[1]

        self.assertEqual(client.get(url).status_code, 405)
        self.assertEqual(client.post(url).status_code, 403)
        self.assertEqual(
            client.get(reverse('patient_list')).status_code, 200)
        self.assertRedirects(
            client.post(url, {'csrfmiddlewaretoken': token}),
            reverse('staff_login'))
        self.assertEqual(
            client.get(reverse('patient_list')).status_code, 302)
