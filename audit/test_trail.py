from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from billing.models import ServicePrice
from billing.services import get_uncharged_consultations
from clinical.models import Consultation
from patients.models import Visit
from pharmacy.forms import PrescriptionItemForm
from pharmacy.models import MedicinePrice

from .activity import record
from .models import ActivityLog
from .tests import IntegrationTests as Records


class TrailTestCase(Records):
    """Reuses the records, not the tests, of the integration tests."""


# Keep the parent's tests from running a second time.
for _name in dir(Records):
    if _name.startswith('test_'):
        setattr(TrailTestCase, _name, None)


class AuditTrailTests(TrailTestCase):

    def trail(self, source='activity', user=None, **query):
        self.client.force_login(user or self.admin)
        return self.client.get(reverse(
            'reports:audit_trail_source', args=[source], query=query))

    def test_only_administrators_and_auditors_open_it(self):
        for user in (self.receptionist, self.nurse, self.doctor, self.lab,
                     self.pharmacist, self.cashier, self.manager):
            self.assertEqual(self.trail(user=user).status_code, 403)
        for user in (self.admin, self.auditor):
            for source in ('activity', 'queue', 'emergency', 'closures'):
                self.assertEqual(
                    self.trail(source, user).status_code, 200)
            self.assertContains(
                self.home(user), reverse('reports:audit_trail'))
        self.assertEqual(self.trail('nothing').status_code, 404)
        self.assertEqual(self.client.post(
            reverse('reports:audit_trail')).status_code, 405)

    def test_auditors_see_no_clinical_or_personal_text(self):
        record('PATIENT_UPDATED', self.receptionist,
               subject='PAT-1', patient=self.jane,
               summary='Changed: Phone Number',
               private_detail='Phone Number: 0700 \u2192 0711')
        for source, hidden, shown in [
            ('queue', 'severe pain', 'Priority Changed'),
            ('emergency', 'Airway clear', 'Clinical Note'),
            ('activity', '0711', 'Changed: Phone Number'),
        ]:
            with self.subTest(source=source):
                self.assertContains(self.trail(source), hidden)
                page = self.trail(source, self.auditor)
                self.assertNotContains(page, hidden)
                self.assertContains(page, shown)

    def test_filters(self):
        record('PRICE_CHANGED', self.admin, subject='Malaria test')
        self.assertContains(self.trail(staff='adm'), 'Malaria test')
        self.assertContains(
            self.trail(staff='nobody'), 'Nothing was recorded')
        self.assertContains(
            self.trail(period='custom', start='2020-01-01',
                       end='2020-01-31'), 'Nothing was recorded')

    def test_log_is_append_only(self):
        entry = record('SIGNED_IN', self.admin)
        with self.assertRaises(ValueError):
            entry.save()
        with self.assertRaises(ValueError):
            entry.delete()

    def test_price_changes_keep_the_old_price(self):
        self.client.force_login(self.admin)
        medicine = MedicinePrice.objects.get()
        fields = {'name': 'Coartem', 'dosage': '20/120', 'is_active': 'on'}
        self.client.post(
            reverse('pharmacy:price_edit', args=[medicine.pk]),
            {**fields, 'unit_price': '12.50'})
        entry = ActivityLog.objects.first()
        self.assertEqual((entry.action, entry.actor),
                         ('PRICE_CHANGED', self.admin))
        self.assertIn('10.00 \u2192 12.5', entry.summary)

        self.client.post(reverse('pharmacy:price_add'), {
            'name': 'Panadol', 'dosage': '500 mg', 'unit_price': '3',
            'is_active': 'on'})
        self.assertEqual(ActivityLog.objects.first().action, 'PRICE_ADDED')

        service = ServicePrice.objects.get()
        url = reverse('billing:service_toggle', args=[service.pk])
        for _ in range(2):
            self.client.post(url, {'activate': 'no'})
        self.assertEqual(ActivityLog.objects.filter(
            summary='Deactivated').count(), 1)

    def test_price_changes_in_django_admin_are_recorded(self):
        self.admin.is_staff = self.admin.is_superuser = True
        self.admin.save()
        self.client.force_login(self.admin)
        medicine = MedicinePrice.objects.get()
        self.client.post(reverse(
            'admin:pharmacy_medicineprice_change', args=[medicine.pk]), {
                'name': 'Coartem', 'dosage': '20/120', 'unit_price': '14',
                'is_active': 'on'})
        entry = ActivityLog.objects.first()
        self.assertEqual(entry.action, 'PRICE_CHANGED')
        self.assertIn('10.00 \u2192 14', entry.summary)

    # Reports --------------------------------------------------

    def test_out_of_range_dates_are_explained(self):
        self.client.force_login(self.auditor)
        for start, end in [('2026-01-01', '9999-12-31'),
                           ('0001-01-01', '2026-01-01')]:
            query = {'period': 'custom', 'start': start, 'end': end}
            page = self.client.get(self.report_url('visits', **query))
            self.assertContains(page, 'Ensure this value is')
            self.assertEqual(self.client.get(reverse(
                'reports:export', args=['visits', 'summary'], query=query,
            )).status_code, 404)

    def test_listings_use_words_on_screen_and_in_csv(self):
        rows = list(self.sections('patients')['visits'].exported())
        self.assertEqual(
            {row[3] for row in rows[1:]}, {'Completed', 'Open'})

    # Charges that are easy to forget -------------------------

    def consultation(self, **visit):
        visit = Visit.objects.create(patient=self.jane, **{
            'status': 'COMPLETED', 'completed_at': timezone.now(), **visit})
        Consultation.objects.create(
            visit=visit, doctor=self.doctor, diagnosis='Flu')
        return visit

    def test_uncharged_consultations_reach_the_cashier(self):
        late = self.consultation()
        self.consultation(status='OPEN', completed_at=None)
        self.consultation(
            completed_at=timezone.now() - timedelta(days=31))
        self.assertEqual(list(get_uncharged_consultations()), [late])

        self.client.force_login(self.cashier)
        page = reverse('billing:dashboard')
        self.assertContains(self.client.get(page), late.visit_number)
        self.client.post(reverse('billing:open_bill', args=[late.pk]))
        late = Visit.objects.get(pk=late.pk)
        bill = reverse('billing:bill_detail', args=[late.bill.pk])
        self.assertContains(self.client.get(bill), 'has not been charged')

        from billing.services import add_service_charge
        add_service_charge(
            late.bill.pk, ServicePrice.objects.get().pk, 1, self.cashier)
        self.assertNotContains(self.client.get(page), late.visit_number)
        self.assertNotContains(self.client.get(bill), 'has not been charged')

    def test_no_reminder_without_a_consultation_price(self):
        self.consultation()
        ServicePrice.objects.update(is_active=False)
        self.assertFalse(get_uncharged_consultations().exists())

    def test_absurd_quantities_are_refused(self):
        for quantity, allowed in [(10000, True), (10001, False), (0, False)]:
            form = PrescriptionItemForm({
                'medicine': 'Coartem', 'dosage': '20/120',
                'instructions': 'Daily', 'quantity_prescribed': quantity})
            self.assertEqual(form.is_valid(), allowed)
