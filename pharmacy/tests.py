from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from clinical.models import Consultation
from emergency.services import open_emergency_case
from patients.models import Patient, Visit
from queues.models import Department, QueueTicket
from queues.services import complete_service

from . import services
from .models import DispensingRecord, Prescription


def medicine(name='Paracetamol', quantity=10):
    return {
        'medicine': name, 'dosage': '500 mg',
        'instructions': 'Three times a day',
        'quantity_prescribed': quantity,
    }


def form_data(*rows):
    data = {'form-TOTAL_FORMS': '5', 'form-INITIAL_FORMS': '0'}
    for index, row in enumerate(rows):
        for key, value in row.items():
            data[f'form-{index}-{key}'] = value
    return data


class PharmacyTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.triage = Department.objects.create(code='TRIAGE', name='Triage')
        cls.opd = Department.objects.create(code='OPD', name='Outpatient')
        for name, role, department in [
            ('receptionist', 'RECEPTIONIST', cls.opd),
            ('nurse', 'NURSE', cls.triage),
            ('doctor', 'DOCTOR', cls.opd),
            ('other_doctor', 'DOCTOR', cls.triage),
            ('pharmacist', 'PHARMACIST', None),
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

    def prescribe(self, *items):
        return services.create_prescription(
            self.visit.pk, list(items) or [medicine()], self.doctor)

    def url(self, name, prescription):
        return reverse(f'pharmacy:{name}', args=[prescription.pk])

    def test_prescribe_then_dispense_in_two_parts_through_the_pages(self):
        consultation = reverse('clinical:consultation', args=[self.ticket.pk])
        page = reverse('pharmacy:prescribe', args=[self.visit.pk])
        self.client.force_login(self.doctor)
        self.assertRedirects(self.client.post(
            consultation, {'history': 'Fever', 'action': 'prescribe'}), page)
        self.assertEqual(self.visit.consultation.history, 'Fever')
        response = self.client.post(page, form_data(
            medicine('Paracetamol', 10), medicine('Amoxicillin', 21)))
        self.assertRedirects(response, consultation)
        rx = Prescription.objects.get()
        self.assertEqual(
            (rx.status, rx.visit, rx.prescribed_by, rx.items.count()),
            ('PENDING', self.visit, self.doctor, 2))

        # The visit closes first; medicines are collected afterwards.
        Consultation.objects.update(diagnosis='Infection')
        complete_service(self.ticket.pk, self.doctor)

        first, second = rx.items.all()
        detail = self.url('detail', rx)
        self.client.force_login(self.pharmacist)
        self.assertContains(
            self.client.get(reverse('pharmacy:dashboard')), 'Amoxicillin')
        response = self.client.post(detail, {
            f'quantity_{first.pk}': '10', f'quantity_{second.pk}': '6',
            'note': 'Rest out of stock',
        }, follow=True)
        self.assertContains(response, 'partially dispensed')
        self.assertContains(response, 'Rest out of stock')
        rx.refresh_from_db()
        self.assertEqual((rx.status, rx.completed_at), ('PARTIAL', None))
        self.assertNotContains(response, f'quantity_{first.pk}')

        self.client.post(detail, {f'quantity_{second.pk}': '15'})
        rx.refresh_from_db()
        self.assertEqual(rx.status, 'DISPENSED')
        self.assertIsNotNone(rx.completed_at)
        self.assertEqual(
            list(DispensingRecord.objects.order_by('id').values_list(
                'item', 'quantity', 'dispensed_by')),
            [(first.pk, 10, self.pharmacist.pk),
             (second.pk, 6, self.pharmacist.pk),
             (second.pk, 15, self.pharmacist.pk)])

        self.client.force_login(self.doctor)
        self.assertContains(self.client.get(consultation), '21 of 21')
        self.assertContains(self.client.get(detail), 'Dispensing History')

    def test_cannot_dispense_more_than_remains(self):
        rx = self.prescribe()
        item = rx.items.get()
        services.dispense(rx.pk, {item.pk: 7}, '', self.pharmacist)
        for quantity in (4, -1):
            with self.assertRaises(ValueError):
                services.dispense(
                    rx.pk, {item.pk: quantity}, '', self.pharmacist)
        self.client.force_login(self.pharmacist)
        response = self.client.post(
            self.url('detail', rx), {f'quantity_{item.pk}': '4'})
        self.assertContains(response, 'less than or equal to 3')
        item.refresh_from_db()
        self.assertEqual(item.quantity_dispensed, 7)
        self.assertEqual(DispensingRecord.objects.count(), 1)

    def test_one_bad_quantity_records_nothing(self):
        rx = self.prescribe(medicine('A', 5), medicine('B', 5))
        first, second = rx.items.all()
        with self.assertRaises(ValueError):
            services.dispense(
                rx.pk, {first.pk: 5, second.pk: 6}, '', self.pharmacist)
        first.refresh_from_db()
        self.assertEqual(first.quantity_dispensed, 0)
        self.assertFalse(DispensingRecord.objects.exists())

    def test_empty_or_foreign_quantities_are_refused(self):
        rx, other = self.prescribe(), self.prescribe()
        with self.assertRaises(ValueError):
            services.dispense(
                rx.pk, {other.items.get().pk: 1}, '', self.pharmacist)
        self.client.force_login(self.pharmacist)
        self.assertContains(
            self.client.post(self.url('detail', rx), {}),
            'at least one medicine')

    def test_finished_prescriptions_cannot_be_dispensed_again(self):
        rx = self.prescribe()
        item = rx.items.get()
        services.dispense(rx.pk, {item.pk: 10}, '', self.pharmacist)
        cancelled = self.prescribe()
        services.cancel_prescription(cancelled.pk, 'Error', self.doctor)
        for prescription in (rx, cancelled):
            with self.assertRaises(ValueError):
                services.dispense(
                    prescription.pk,
                    {prescription.items.get().pk: 1}, '', self.pharmacist)

    def test_cancellation_rules(self):
        rx = self.prescribe()
        with self.assertRaises(PermissionError):
            services.cancel_prescription(rx.pk, 'Error', self.other_doctor)
        for user in (self.nurse, self.pharmacist, self.admin):
            with self.assertRaises(PermissionError):
                services.cancel_prescription(rx.pk, 'Error', user)
        services.dispense(
            rx.pk, {rx.items.get().pk: 1}, '', self.pharmacist)
        with self.assertRaises(ValueError):
            services.cancel_prescription(rx.pk, 'Error', self.doctor)
        pending = self.prescribe()
        self.client.force_login(self.doctor)
        self.assertContains(
            self.client.get(self.url('detail', pending)),
            self.url('cancel', pending))
        url = self.url('cancel', pending)
        for data, message in [
            ({'reason': 'Allergy'}, 'Confirm the cancellation'),
            ({'confirmed': 'yes', 'reason': ' '}, 'A reason is required'),
        ]:
            self.assertContains(
                self.client.post(url, data, follow=True), message)
            pending.refresh_from_db()
            self.assertEqual(pending.status, 'PENDING')
        page = self.client.post(
            url, {'confirmed': 'yes', 'reason': 'Allergy'}, follow=True)
        self.assertContains(
            page,
            f'Prescription {pending.prescription_number} has been cancelled.')
        self.assertContains(page, 'Reason: Allergy')
        pending.refresh_from_db()
        self.assertEqual(
            (pending.status, pending.cancellation_reason,
             pending.cancelled_by),
            ('CANCELLED', 'Allergy', self.doctor))
        self.assertIsNotNone(pending.cancelled_at)
        self.assertContains(
            self.client.post(
                url, {'confirmed': 'yes', 'reason': 'Again'}, follow=True),
            'This prescription has already been cancelled.')
        pending.refresh_from_db()
        self.assertEqual(pending.cancellation_reason, 'Allergy')
        self.assertContains(
            self.client.get(reverse(
                'patient_history', args=[self.patient.pk])),
            'Reason: Allergy')

    def test_incomplete_prescriptions_are_rejected(self):
        page = reverse('pharmacy:prescribe', args=[self.visit.pk])
        self.client.force_login(self.doctor)
        for rows in ([], [medicine(quantity=0)],
                     [{**medicine(), 'dosage': ''}],
                     [medicine(), {'medicine': 'Only a name'}]):
            with self.subTest(rows=rows):
                response = self.client.post(page, form_data(*rows))
                self.assertEqual(response.status_code, 200)
        self.assertFalse(Prescription.objects.exists())

    def test_prescribing_needs_an_active_consultation(self):
        with self.assertRaises(ValueError):
            services.create_prescription(
                self.visit.pk, [medicine()], self.other_doctor)
        QueueTicket.objects.update(status='WAITING')
        with self.assertRaises(ValueError):
            self.prescribe()

    def test_form_does_not_open_for_a_finished_visit(self):
        page = reverse('pharmacy:prescribe', args=[self.visit.pk])
        self.client.force_login(self.doctor)
        self.assertEqual(self.client.get(page).status_code, 200)
        QueueTicket.objects.update(status='COMPLETED')
        response = self.client.get(page, follow=True)
        self.assertRedirects(
            response, reverse('patient_detail', args=[self.patient.pk]))
        self.assertContains(response, 'only while the patient is in an OPD')

    def test_emergency_prescriptions_come_first(self):
        routine = self.prescribe()
        case = open_emergency_case(
            self.make_patient('Ann').pk, 'Collapse', self.nurse)
        self.client.force_login(self.other_doctor)
        page = reverse('pharmacy:prescribe', args=[case.visit_id])
        detail = reverse('emergency:detail', args=[case.pk])
        self.assertContains(self.client.get(detail), page)
        self.assertRedirects(
            self.client.post(page, form_data(medicine('Adrenaline', 1))),
            detail)
        self.assertContains(self.client.get(detail), 'Adrenaline')
        self.client.force_login(self.pharmacist)
        response = self.client.get(reverse('pharmacy:dashboard'))
        pending = list(response.context['sections'][0][1])
        self.assertEqual(
            [rx.visit_id for rx in pending], [case.visit_id, routine.visit_id])

    def test_permissions(self):
        rx = self.prescribe()
        detail = self.url('detail', rx)
        pages = [
            reverse('pharmacy:dashboard'), detail,
            reverse('pharmacy:prescribe', args=[self.visit.pk]),
        ]
        quantities = {f'quantity_{rx.items.get().pk}': '1'}
        for user, expected in [
            (self.pharmacist, [200, 200, 403]),
            (self.admin, [200, 200, 403]),
            (self.doctor, [403, 200, 200]),
            (self.nurse, [403] * 3),
            (self.receptionist, [403] * 3),
            (self.lab, [403] * 3),
        ]:
            self.client.force_login(user)
            with self.subTest(user=user.username):
                self.assertEqual(
                    [self.client.get(p).status_code for p in pages], expected)
                if user != self.pharmacist:
                    self.assertEqual(
                        self.client.post(detail, quantities).status_code, 403)
        self.assertFalse(DispensingRecord.objects.exists())

    def test_dispensing_records_are_permanent(self):
        rx = self.prescribe()
        services.dispense(
            rx.pk, {rx.items.get().pk: 1}, '', self.pharmacist)
        record = DispensingRecord.objects.get()
        with self.assertRaises(ValueError):
            record.save()
        with self.assertRaises(ValueError):
            record.delete()

    def test_later_consultation_links_to_earlier_prescription(self):
        rx = self.prescribe()
        Consultation.objects.create(
            visit=self.visit, doctor=self.doctor, diagnosis='Flu')
        complete_service(self.ticket.pk, self.doctor)
        later = QueueTicket.objects.create(
            visit=Visit.objects.create(patient=self.patient),
            department=self.opd, status='IN_SERVICE')
        self.client.force_login(self.doctor)
        self.assertContains(
            self.client.get(reverse(
                'clinical:consultation', args=[later.pk])),
            self.url('detail', rx))
