from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from audit.models import ActivityLog
from queues.models import Department, QueueTicket

from .models import Patient, Visit


DETAILS = {
    'first_name': 'Jane', 'last_name': 'Doe', 'gender': 'F',
    'date_of_birth': '1990-05-17', 'phone_number': '0712 345 678',
}


class RegistrationTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.triage = Department.objects.create(code='TRIAGE', name='Triage')
        for role in ('ADMIN', 'RECEPTIONIST', 'NURSE', 'DOCTOR',
                     'QUEUE_MANAGER', 'CASHIER'):
            setattr(cls, role.lower(), User.objects.create_user(
                role.lower(), role=role, assigned_department=cls.triage))

    def setUp(self):
        self.client.force_login(self.receptionist)

    def register(self, **changes):
        return self.client.post(
            reverse('patient_register'), {**DETAILS, **changes}, follow=True)

    def edit(self, patient, **changes):
        url = reverse('patient_edit', args=[patient.pk])
        seen = self.client.get(url).context['seen_version']
        return lambda: self.client.post(
            url, {**DETAILS, 'seen_version': seen, **changes}, follow=True)

    def test_impossible_details_are_refused(self):
        tomorrow = timezone.localdate() + timedelta(days=1)
        for field, value, message in [
            ('date_of_birth', tomorrow, 'cannot be in the future'),
            ('date_of_birth', '1700-01-01', 'Check the year'),
            ('date_of_birth', '', 'required'),
            ('phone_number', 'not a phone', 'Enter a phone number'),
            ('phone_number', '123', 'Enter a phone number'),
            ('emergency_contact_phone', 'mother', 'Enter a phone number'),
            ('first_name', '12345 !!', 'containing letters'),
            ('last_name', '   ', 'required'),
        ]:
            with self.subTest(field=field, value=value):
                self.assertContains(self.register(**{field: value}), message)
        self.assertFalse(Patient.objects.exists())

    def test_ordinary_details_are_accepted(self):
        for changes in [
            {'phone_number': '+254 (712) 345-678'}, {'phone_number': ''},
            {'first_name': "N'Golo"}, {'first_name': 'Wanjir\u0169'},
            {'first_name': 'Twin 2'},
            {'first_name': 'Newborn',
             'date_of_birth': timezone.localdate()},
        ]:
            with self.subTest(changes=changes):
                before = Patient.objects.count()
                self.register(**{'last_name': f'Doe{"x" * before}',
                                 **changes})
                self.assertEqual(Patient.objects.count(), before + 1)

    def test_likely_duplicates_need_confirmation(self):
        self.register()
        first = Patient.objects.get()
        response = self.register(first_name='JANE', phone_number='')
        self.assertContains(response, first.patient_number)
        self.assertContains(response, 'may already be registered')
        self.assertEqual(Patient.objects.count(), 1)

        self.register(confirm_new='yes')
        self.assertEqual(Patient.objects.count(), 2)
        self.assertIn(
            first.patient_number, ActivityLog.objects.filter(
                action='PATIENT_REGISTERED').first().summary)

        self.register(date_of_birth='1991-05-17')
        self.assertEqual(Patient.objects.count(), 3)

    def test_registration_names_who_did_it(self):
        self.register()
        entry = ActivityLog.objects.get(action='PATIENT_REGISTERED')
        self.assertEqual(
            (entry.actor, entry.patient),
            (self.receptionist, Patient.objects.get()))

    def test_details_can_be_corrected_and_old_values_are_kept(self):
        self.register()
        patient = Patient.objects.get()
        number = patient.patient_number
        page = self.client.get(reverse('patient_edit', args=[patient.pk]))
        self.assertContains(page, 'value="1990-05-17"')

        response = self.edit(
            patient, last_name='Otieno', gender='U')()
        patient.refresh_from_db()
        self.assertEqual(
            (patient.last_name, patient.patient_number), ('Otieno', number))
        self.assertContains(response, 'Last Name: Doe \u2192 Otieno')
        entry = ActivityLog.objects.get(action='PATIENT_UPDATED')
        self.assertEqual(entry.summary, 'Changed: Last Name, Gender')
        self.assertIn(
            'Gender: Female \u2192 Undisclosed', entry.private_detail)

        self.edit(patient, last_name='Otieno', gender='U')()
        self.assertEqual(
            ActivityLog.objects.filter(action='PATIENT_UPDATED').count(), 1)

        self.edit(patient, date_of_birth='2090-01-01')()
        patient.refresh_from_db()
        self.assertEqual(patient.date_of_birth.year, 1990)

    def test_an_old_page_cannot_undo_a_correction(self):
        self.register()
        patient = Patient.objects.get()
        first = self.edit(patient, phone_number='0700 000 001')
        second = self.edit(patient, phone_number='0700 000 002')
        first()
        self.assertContains(second(), 'Someone else changed this entry')
        patient.refresh_from_db()
        self.assertEqual(patient.phone_number, '0700 000 001')

    def test_only_registration_staff_can_edit(self):
        self.register()
        patient = Patient.objects.get()
        url = reverse('patient_edit', args=[patient.pk])
        profile = reverse('patient_detail', args=[patient.pk])
        for user in (self.nurse, self.doctor, self.queue_manager,
                     self.cashier):
            self.client.force_login(user)
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(
                self.client.post(url, DETAILS).status_code, 403)
            if user != self.cashier:
                page = self.client.get(profile)
                self.assertNotContains(page, url)
                self.assertNotContains(page, 'Changes to These Details')
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(profile), url)

    def test_search_matches_every_word(self):
        self.register(middle_name='Atieno')
        self.register(first_name='John')
        for query, found in [
            ('Jane Doe', 1), ('doe  jane', 1), ('Atieno Doe', 1),
            ('Doe', 2), ('Jane Smith', 0), ('', 2), ('Jane 0712', 1),
        ]:
            with self.subTest(query=query):
                page = self.client.get(
                    reverse('patient_list'), {'q': query})
                self.assertEqual(len(page.context['page_obj']), found)

    def test_second_visit_needs_confirmation(self):
        self.register()
        patient = Patient.objects.get()
        old = Visit.objects.create(patient=patient)
        url = reverse('visit_register', args=[patient.pk])
        self.assertContains(self.client.get(url), old.visit_number)

        response = self.client.post(url, {'reason_for_visit': 'Cough'})
        self.assertContains(response, 'needs another visit')
        self.assertEqual(patient.visits.count(), 1)

        self.client.post(
            url, {'reason_for_visit': 'Cough', 'confirm_new': 'yes'})
        self.assertEqual(patient.visits.count(), 2)
        self.assertEqual(QueueTicket.objects.count(), 1)
        old.refresh_from_db()
        self.assertEqual(old.status, 'OPEN')
