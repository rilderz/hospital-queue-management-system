import uuid
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from laboratory.models import LabRequest
from patients.models import Patient, Visit
from pharmacy.models import (
    DispensingRecord,
    MedicinePrice,
    Prescription,
    PrescriptionItem,
)
from pharmacy.services import dispense

from . import services
from .models import Bill, BillItem, Payment, ServicePrice


class BillingTests(TestCase):

    @classmethod
    def setUpTestData(cls):
        for name, role in [
            ('admin', 'ADMIN'), ('cashier', 'CASHIER'),
            ('doctor', 'DOCTOR'), ('pharmacist', 'PHARMACIST'),
            ('nurse', 'NURSE'), ('lab', 'LABORATORY'),
            ('receptionist', 'RECEPTIONIST'), ('auditor', 'AUDITOR'),
        ]:
            setattr(cls, name, User.objects.create_user(
                name, password='test-pass', role=role))
        cls.consultation = ServicePrice.objects.create(
            code='cons-01', name='General Consultation',
            category='CONSULTATION', unit_price=Decimal('500.00'))
        cls.dressing = ServicePrice.objects.create(
            code='PROC-01', name='Wound Dressing',
            category='PROCEDURE', unit_price=Decimal('250.50'))
        cls.blood_count = ServicePrice.objects.create(
            code='LAB-01', name='Full Blood Count',
            category='LABORATORY', unit_price=Decimal('800.00'))
        cls.paracetamol = MedicinePrice.objects.create(
            name='Paracetamol', dosage='500 mg tablet',
            unit_price=Decimal('2.50'))
        cls.patient = Patient.objects.create(
            first_name='Jane', last_name='Doe',
            date_of_birth='1990-01-01', gender='F')
        # Billing must work after the visit has closed.
        cls.visit = Visit.objects.create(
            patient=cls.patient, status='COMPLETED')

    # Helpers ------------------------------------------------

    def bill(self, *charges):
        bill = services.open_bill(self.visit.pk, self.cashier)
        for service, quantity in charges:
            services.add_service_charge(
                bill.pk, service.pk, quantity, self.cashier)
        bill.refresh_from_db()
        return bill

    def pay(self, bill, amount, method='CASH', **kwargs):
        payment = services.record_payment(
            bill.pk, Decimal(amount), method, self.cashier, **kwargs)
        bill.refresh_from_db()
        return payment

    def prescribe(self, quantity=30, medicine='paracetamol ',
                  dosage='500 MG tablet'):
        prescription = Prescription.objects.create(
            visit=self.visit, prescribed_by=self.doctor)
        return PrescriptionItem.objects.create(
            prescription=prescription, medicine=medicine, dosage=dosage,
            instructions='As directed', quantity_prescribed=quantity)

    def give(self, item, quantity):
        dispense(
            item.prescription_id, {item.pk: quantity}, '', self.pharmacist)

    def lab_request(self, status='COMPLETED', visit=None):
        return LabRequest.objects.create(
            visit=visit or self.visit, test_name='full blood count',
            status=status)

    def url(self, name, *args):
        return reverse(f'billing:{name}', args=args)

    def service_data(self, **changes):
        return {
            'code': 'xray-01', 'name': 'Chest X-Ray', 'category': 'OTHER',
            'unit_price': '1500', 'is_active': 'on', **changes,
        }

    # Catalogue ----------------------------------------------

    def test_admin_creates_updates_and_deactivates_prices(self):
        self.client.force_login(self.admin)
        self.client.post(self.url('service_add'), self.service_data())
        service = ServicePrice.objects.get(code='XRAY-01')
        self.assertEqual(service.unit_price, Decimal('1500.00'))

        self.client.post(
            self.url('service_edit', service.pk),
            self.service_data(unit_price='1750.50'))
        service.refresh_from_db()
        self.assertEqual(service.unit_price, Decimal('1750.50'))

        response = self.client.post(
            self.url('service_toggle', service.pk), follow=True)
        self.assertContains(response, 'Chest X-Ray is now inactive')
        response = self.client.get(self.url('service_list'), {'q': 'x-ray'})
        self.assertContains(response, 'Chest X-Ray')
        self.assertNotContains(response, 'Wound Dressing')

    def test_invalid_catalogue_entries_are_rejected(self):
        self.client.force_login(self.admin)
        count = ServicePrice.objects.count()
        for changes in (
            {'unit_price': '0'}, {'unit_price': '-5'},
            {'unit_price': 'abc'}, {'unit_price': '1.234'},
            {'code': 'Cons-01'}, {'name': ''},
        ):
            with self.subTest(changes=changes):
                response = self.client.post(
                    self.url('service_add'), self.service_data(**changes))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'text-danger')
        self.assertEqual(ServicePrice.objects.count(), count)

    def test_admin_manages_medicine_prices(self):
        self.client.force_login(self.admin)
        data = {'name': 'Amoxicillin', 'dosage': '250 mg capsule',
                'unit_price': '10', 'is_active': 'on'}
        self.client.post(reverse('pharmacy:price_add'), data)
        medicine = MedicinePrice.objects.get(name='Amoxicillin')
        # The same medicine cannot be listed twice, whatever the case.
        self.assertContains(
            self.client.post(
                reverse('pharmacy:price_add'), {**data, 'name': 'AMOXICILLIN'}),
            'already has a price')
        self.client.post(
            reverse('pharmacy:price_edit', args=[medicine.pk]),
            {**data, 'unit_price': '12'})
        medicine.refresh_from_db()
        self.assertEqual(medicine.unit_price, 12)

    # Bills and service charges ------------------------------

    def test_cashier_finds_patient_opens_bill_and_adds_charges(self):
        self.client.force_login(self.cashier)
        for query in ('jane doe', self.patient.patient_number,
                      self.visit.visit_number):
            self.assertContains(
                self.client.get(self.url('patient_search'), {'q': query}),
                self.url('patient_billing', self.patient.pk))
        page = self.client.get(self.url('patient_billing', self.patient.pk))
        self.assertContains(page, self.url('open_bill', self.visit.pk))

        for _ in range(2):  # Opening again must not create another bill.
            self.client.post(self.url('open_bill', self.visit.pk))
        bill = Bill.objects.get()
        self.assertEqual(
            (bill.visit, bill.patient, bill.created_by, bill.status),
            (self.visit, self.patient, self.cashier, 'UNPAID'))

        add = self.url('add_charge', bill.pk)
        data = {'service': self.dressing.pk, 'quantity': '3',
                'submission_key': uuid.uuid4()}
        review = self.client.post(add, data)
        self.assertContains(review, 'KES 751.50')
        self.assertFalse(BillItem.objects.exists())
        response = self.client.post(
            add, {**data, 'expected_price': '250.50'}, follow=True)
        self.assertContains(response, 'Wound Dressing added')

        # A double click on Confirm adds nothing.
        response = self.client.post(
            add, {**data, 'expected_price': '250.50'}, follow=True)
        self.assertContains(response, 'already submitted')
        item = BillItem.objects.get()
        self.assertEqual(
            (item.quantity, item.unit_price, item.amount, item.added_by),
            (3, Decimal('250.50'), Decimal('751.50'), self.cashier))

    def test_totals_with_several_charges(self):
        bill = self.bill((self.consultation, 1), (self.dressing, 2))
        self.assertEqual(
            (bill.items.count(), bill.total_charges, bill.total_paid,
             bill.balance, bill.status),
            (2, Decimal('1001.00'), 0, Decimal('1001.00'), 'UNPAID'))

    def test_a_visit_cannot_have_two_bills(self):
        self.bill()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Bill.objects.create(visit=self.visit)

    def test_invalid_charges_are_rejected(self):
        bill = self.bill()
        for quantity in (0, -1, 1.5, '2', True, None):
            with self.subTest(quantity=quantity):
                with self.assertRaises(ValueError):
                    services.add_service_charge(
                        bill.pk, self.dressing.pk, quantity, self.cashier)
        self.dressing.is_active = False
        self.dressing.save()
        with self.assertRaises(ValueError):
            services.add_service_charge(
                bill.pk, self.dressing.pk, 1, self.cashier)
        self.client.force_login(self.cashier)
        for service, quantity in [
            (self.dressing, 1), (self.consultation, 0),
            (self.consultation, -2), (self.blood_count, 1),
        ]:
            response = self.client.post(
                self.url('add_charge', bill.pk),
                {'service': service.pk, 'quantity': quantity,
                 'submission_key': uuid.uuid4(), 'expected_price': '1'})
            self.assertContains(response, 'text-danger')
        self.assertFalse(BillItem.objects.exists())

    def test_old_charges_keep_their_price(self):
        bill = self.bill((self.consultation, 1))
        self.consultation.unit_price = Decimal('900.00')
        self.consultation.save()
        bill.refresh_from_db()
        self.assertEqual(bill.items.get().unit_price, Decimal('500.00'))
        self.assertEqual(bill.total_charges, Decimal('500.00'))

        # A cashier who reviewed the old price must review again.
        self.client.force_login(self.cashier)
        response = self.client.post(
            self.url('add_charge', bill.pk),
            {'service': self.consultation.pk, 'quantity': 1,
             'submission_key': uuid.uuid4(), 'expected_price': '500.00'})
        self.assertContains(response, 'has changed to KES 900.00')
        self.assertEqual(bill.items.count(), 1)

    # Medicines ----------------------------------------------

    def test_medicines_are_charged_as_dispensed(self):
        item = self.prescribe(30)
        self.assertFalse(Bill.objects.exists())  # Prescribed only.

        self.give(item, 10)
        self.paracetamol.unit_price = Decimal('3.00')
        self.paracetamol.save()
        self.give(item, 20)

        bill = Bill.objects.get(visit=self.visit)
        self.assertEqual(
            list(bill.items.values_list('quantity', 'unit_price', 'amount')),
            [(10, Decimal('2.50'), Decimal('25.00')),
             (20, Decimal('3.00'), Decimal('60.00'))])
        self.assertEqual(bill.total_charges, Decimal('85.00'))
        self.assertEqual(
            set(bill.items.values_list('dispensing_record', flat=True)),
            set(DispensingRecord.objects.values_list('pk', flat=True)))

    def test_dispensing_after_payment_reopens_the_balance(self):
        bill = self.bill((self.consultation, 1))
        self.pay(bill, '500')
        self.assertEqual(bill.status, 'PAID')
        self.give(self.prescribe(10), 10)
        bill.refresh_from_db()
        self.assertEqual(
            (bill.status, bill.balance), ('PARTIALLY_PAID', Decimal('25.00')))

    def test_dispensing_cannot_be_charged_twice(self):
        self.give(self.prescribe(10), 10)
        bill = Bill.objects.get()
        record = DispensingRecord.objects.get()
        with self.assertRaises(ValueError):
            services.price_dispensing(
                bill.pk, record.pk, self.paracetamol, self.cashier)
        with self.assertRaises(IntegrityError), transaction.atomic():
            services.charge_dispensing(record, self.pharmacist)
        bill.refresh_from_db()
        self.assertEqual(bill.total_charges, Decimal('25.00'))

    def test_pharmacist_chooses_the_price_on_the_dispensing_page(self):
        item = self.prescribe(10, 'Panadol', '500 mg')
        self.client.force_login(self.pharmacist)
        page = reverse('pharmacy:detail', args=[item.prescription_id])
        self.assertContains(self.client.get(page), 'Not on the price list')
        response = self.client.post(page, {
            f'quantity_{item.pk}': '10',
            f'medicine_{item.pk}': self.paracetamol.pk,
        }, follow=True)
        self.assertContains(response, 'at KES 2.50 each')
        self.assertEqual(Bill.objects.get().total_charges, Decimal('25.00'))

    def test_unlisted_medicine_waits_for_the_cashier(self):
        self.give(self.prescribe(4, 'Panadol', '500 mg'), 4)
        bill = Bill.objects.get()
        record = DispensingRecord.objects.get()
        self.assertEqual((bill.total_charges, record.unit_price), (0, None))

        self.client.force_login(self.cashier)
        self.assertContains(
            self.client.get(self.url('dashboard')), self.visit.visit_number)
        charge = self.url('charge_medicine', bill.pk, record.pk)
        self.assertContains(
            self.client.get(self.url('bill_detail', bill.pk)), charge)
        for message in ('Panadol 500 mg added', 'already been charged'):
            self.assertContains(
                self.client.post(
                    charge, {'medicine': self.paracetamol.pk}, follow=True),
                message)
        bill.refresh_from_db()
        self.assertEqual(bill.total_charges, Decimal('10.00'))
        self.assertNotContains(
            self.client.get(self.url('dashboard')), self.visit.visit_number)

    # Laboratory ---------------------------------------------

    def test_laboratory_test_is_charged_once(self):
        test = self.lab_request()
        self.client.force_login(self.cashier)
        self.assertContains(
            self.client.get(self.url('dashboard')), self.visit.visit_number)
        bill = self.bill()
        charge = self.url('charge_test', bill.pk, test.pk)
        self.assertContains(
            self.client.get(self.url('bill_detail', bill.pk)), charge)
        # The matching service is already selected.
        self.assertContains(
            self.client.get(charge),
            f'<option value="{self.blood_count.pk}" selected>')
        for expected in ('Full Blood Count', 'already been charged'):
            response = self.client.post(charge, {
                'service': self.blood_count.pk, 'quantity': '1',
                'submission_key': uuid.uuid4(), 'expected_price': '800.00',
            }, follow=True)
            self.assertContains(response, expected)
        item = BillItem.objects.get()
        self.assertEqual(
            (item.lab_request, item.amount), (test, Decimal('800.00')))

    def test_laboratory_charging_rules(self):
        bill = self.bill()
        other = Visit.objects.create(patient=self.patient)
        for service, test, quantity in [
            (self.blood_count, None, 1),
            (self.blood_count, self.lab_request(visit=other), 1),
            (self.blood_count, self.lab_request('PENDING'), 1),
            (self.blood_count, self.lab_request('CANCELLED'), 1),
            (self.blood_count, self.lab_request(), 2),
            (self.consultation, self.lab_request(), 1),
        ]:
            with self.assertRaises(ValueError):
                services.add_service_charge(
                    bill.pk, service.pk, quantity, self.cashier,
                    lab_request_id=test and test.pk)
        self.assertFalse(BillItem.objects.exists())

    # Payments and receipts ----------------------------------

    def test_partial_then_full_payment(self):
        bill = self.bill((self.consultation, 2))
        first = self.pay(bill, '300.25')
        self.assertEqual(
            (bill.status, bill.balance),
            ('PARTIALLY_PAID', Decimal('699.75')))
        second = self.pay(bill, '699.75', 'MPESA', reference='QWE123')
        self.assertEqual((bill.status, bill.balance), ('PAID', 0))
        self.assertEqual(bill.payments.count(), 2)
        self.assertNotEqual(first.receipt_number, second.receipt_number)
        first.refresh_from_db()
        self.assertEqual(
            (first.amount, first.previously_paid, first.balance_after),
            (Decimal('300.25'), 0, Decimal('699.75')))
        self.assertEqual(
            (second.previously_paid, second.balance_after),
            (Decimal('300.25'), 0))
        with self.assertRaises(ValueError):
            self.pay(bill, '1')

    def test_invalid_payments_are_rejected(self):
        bill = self.bill((self.consultation, 1))
        for amount in ('0', '-1', '500.01', 'NaN', 'Infinity', '1.005',
                       'abc', None, 100.0):
            with self.subTest(amount=amount):
                with self.assertRaises(ValueError):
                    services.record_payment(
                        bill.pk, amount, 'CASH', self.cashier)
        for method in ('BARTER', 'CARD'):  # Card needs a reference.
            with self.assertRaises(ValueError):
                self.pay(bill, '10', method)
        self.client.force_login(self.cashier)
        response = self.client.post(self.url('add_payment', bill.pk), {
            'amount': '600', 'method': 'CASH',
            'submission_key': uuid.uuid4()})
        self.assertContains(response, 'more than the outstanding balance')
        self.assertFalse(Payment.objects.exists())

    def test_payment_page_records_once_and_shows_the_receipt(self):
        bill = self.bill((self.consultation, 1))
        self.client.force_login(self.cashier)
        page = self.url('add_payment', bill.pk)
        data = {'amount': '500', 'method': 'MPESA', 'reference': 'SFT9XK21',
                'notes': 'Paid by sister', 'submission_key': uuid.uuid4()}
        response = self.client.post(page, data, follow=True)
        payment = Payment.objects.get()
        for text in (
            payment.receipt_number, bill.bill_number, 'Jane', 'Doe',
            self.patient.patient_number, self.visit.visit_number,
            'M-PESA', 'SFT9XK21', 'KES 500.00', 'KES 0.00', 'cashier',
            'Hospital Queue Management System', 'window.print()',
        ):
            self.assertContains(response, text)
        response = self.client.post(page, data, follow=True)
        self.assertContains(response, 'Nothing was added this time')
        self.assertEqual(Payment.objects.count(), 1)

        # The receipt can be found again later.
        self.assertRedirects(
            self.client.get(self.url('payment_list'),
                            {'q': payment.receipt_number.lower()}),
            self.url('receipt', payment.pk))

    def test_receipt_does_not_change_when_the_bill_does(self):
        bill = self.bill((self.consultation, 1))
        payment = self.pay(bill, '200')
        self.bill((self.dressing, 1))
        self.client.force_login(self.cashier)
        response = self.client.get(self.url('receipt', payment.pk))
        self.assertContains(response, 'KES 300.00')
        self.assertNotContains(response, '750.50')

    def test_financial_records_are_permanent(self):
        bill = self.bill((self.consultation, 1))
        for record in (self.pay(bill, '100'), bill.items.get()):
            with self.assertRaises(ValueError):
                record.save()
            with self.assertRaises(ValueError):
                record.delete()
        root = User.objects.create_superuser(
            'root', password='test-pass', role='ADMIN')
        self.client.force_login(root)
        payment = Payment.objects.get()
        for action in ('change', 'delete'):
            self.assertEqual(
                self.client.post(
                    f'/admin/billing/payment/{payment.pk}/{action}/',
                    {'post': 'yes', 'amount': '1'}).status_code, 403)

    # Lists, summaries and access ----------------------------

    def test_dashboard_lists_and_summary(self):
        bill = self.bill((self.consultation, 2))
        self.pay(bill, '400')
        self.client.force_login(self.admin)
        response = self.client.get(self.url('dashboard'))
        totals = response.context['totals']
        self.assertEqual(
            [totals[k] for k in ('bill_count', 'unpaid', 'partial', 'paid',
                                 'received', 'outstanding')],
            [1, 0, 1, 0, 400, 600])
        for params, found in [
            ({'status': 'PARTIALLY_PAID'}, True), ({'status': 'PAID'}, False),
            ({'q': bill.bill_number}, True),
            ({'q': self.visit.visit_number}, True),
            ({'q': self.patient.patient_number}, True),
            ({'q': 'nothing'}, False),
        ]:
            with self.subTest(params=params):
                page = self.client.get(self.url('bill_list'), params)
                self.assertEqual(
                    self.url('bill_detail', bill.pk) in page.content.decode(),
                    found)
        response = self.client.get(self.url('summary'))
        self.assertEqual(response.context['by_method'], [('Cash', 1, 400)])
        self.assertEqual(
            response.context['by_category'], [('Consultation', 1, 1000)])

    def test_access_by_role(self):
        bill = self.bill((self.consultation, 1))
        payment = self.pay(bill, '100')
        view = [
            self.url('dashboard'), self.url('bill_list'),
            self.url('payment_list'), self.url('patient_search'),
            self.url('patient_billing', self.patient.pk),
            self.url('bill_detail', bill.pk),
            self.url('receipt', payment.pk), self.url('service_list'),
        ]
        cashier_only = [
            self.url('add_charge', bill.pk), self.url('add_payment', bill.pk),
        ]
        admin_only = [
            self.url('service_add'), self.url('summary'),
            self.url('service_edit', self.dressing.pk),
            reverse('pharmacy:price_add'),
        ]
        for user, allowed in [
            (self.cashier, view + cashier_only),
            (self.admin, view + admin_only),
            (self.doctor, []), (self.pharmacist, []), (self.nurse, []),
            (self.lab, []), (self.receptionist, []), (self.auditor, []),
        ]:
            self.client.force_login(user)
            for page in view + cashier_only + admin_only:
                with self.subTest(user=user.username, page=page):
                    self.assertEqual(
                        self.client.get(page).status_code,
                        200 if page in allowed else 403)
            if user != self.cashier:
                response = self.client.post(
                    self.url('add_payment', bill.pk),
                    {'amount': '1', 'method': 'CASH',
                     'submission_key': uuid.uuid4()})
                self.assertEqual(response.status_code, 403)
                with self.assertRaises(PermissionError):
                    services.record_payment(bill.pk, '1', 'CASH', user)
        self.assertEqual(Payment.objects.count(), 1)
        self.client.logout()
        self.assertEqual(self.client.get(view[0]).status_code, 302)

    def test_every_billing_link_works(self):
        self.lab_request()
        self.pay(self.bill((self.consultation, 1)), '100')
        for user in (self.cashier, self.admin):
            self.client.force_login(user)
            seen, waiting = set(), ['/accounts/dashboard/']
            while waiting:
                page = waiting.pop()
                if page in seen or not page.startswith('/'):
                    continue
                # The test client does not serve style sheets.
                if page.startswith('/static/'):
                    continue
                seen.add(page)
                response = self.client.get(page, follow=True)
                with self.subTest(user=user.username, page=page):
                    self.assertEqual(response.status_code, 200)
                if page.startswith(('/billing/', '/accounts/dashboard')):
                    waiting += [
                        part.split('"')[0].replace('&amp;', '&') for part in
                        response.content.decode().split('href="')[1:]
                    ]
            self.assertGreater(len(seen), 12)
