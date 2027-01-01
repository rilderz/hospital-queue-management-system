"""
Simultaneous staff actions, tested on real PostgreSQL connections.

Each operation runs in its own thread, and so on its own connection.
hold() keeps the first transaction open until PostgreSQL reports that it
is blocking the second. race() releases several operations together.
SQLite has no row locks, so these tests are skipped there.
"""

import random
import threading
import time
from collections import namedtuple
from decimal import Decimal
from html.parser import HTMLParser
from unittest import SkipTest

from django.db import IntegrityError, connection, transaction
from django.test import Client, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse

from accounts.models import User
from billing import services as billing
from billing.models import Bill, BillItem, Payment, ServicePrice
from clinical.models import Consultation, TriageAssessment
from clinical.services import save_consultation
from emergency.models import EmergencyCase, EmergencyCaseEvent
from emergency.services import close_case, open_emergency_case
from laboratory import services as laboratory
from laboratory.models import LabRequest
from patients.models import Patient, Visit, VisitClosure
from patients.services import close_visit
from pharmacy import services as pharmacy
from pharmacy.models import DispensingRecord, MedicinePrice, Prescription
from queues import services as queues
from queues.models import Department, QueueEvent, QueueTicket


ACTIVE = ['WAITING', 'CALLED', 'IN_SERVICE']
WAIT = 20
Held = namedtuple('Held', 'first second blocked')


def outcome(operation):
    """The operation's result, or the error it raised."""

    try:
        return operation()
    except Exception as error:
        return error


class HiddenFields(HTMLParser):
    """Collects the hidden inputs of one form, as a browser would."""

    def __init__(self, action):
        super().__init__()
        self.action, self.inside, self.data = action, False, {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'form':
            self.inside = (
                attrs.get('method', '').lower() == 'post'
                and attrs.get('action') == self.action)
        elif self.inside and tag == 'input' and attrs['type'] == 'hidden':
            self.data[attrs['name']] = attrs.get('value', '')

    def handle_endtag(self, tag):
        if tag == 'form':
            self.inside = False


@skipUnlessDBFeature('has_select_for_update')
class ConcurrencyTestCase(TransactionTestCase):

    @classmethod
    def setUpClass(cls):
        # Other threads open their own connections, and these tests empty
        # every table, so they must never meet anything but a test database.
        if not connection.settings_dict['NAME'].startswith('test_'):
            raise SkipTest('Needs a separate PostgreSQL test database')
        super().setUpClass()

    def setUp(self):
        self.triage, self.opd, self.ward = [
            Department.objects.create(code=code, name=name)
            for code, name in [
                ('TRIAGE', 'Triage'), ('OPD', 'General Outpatient'),
                ('LAB', 'Laboratory')]
        ]
        for name, role, department in [
            ('reception', 'RECEPTIONIST', self.triage),
            ('manager', 'QUEUE_MANAGER', self.triage),
            ('manager2', 'QUEUE_MANAGER', self.triage),
            ('nurse', 'NURSE', self.triage), ('nurse2', 'NURSE', self.triage),
            ('doctor', 'DOCTOR', self.opd), ('doctor2', 'DOCTOR', self.opd),
            ('lab', 'LABORATORY', self.ward), ('lab2', 'LABORATORY', self.ward),
            ('pharmacist', 'PHARMACIST', None),
            ('pharmacist2', 'PHARMACIST', None),
            ('cashier', 'CASHIER', None), ('cashier2', 'CASHIER', None),
            ('admin', 'ADMIN', None), ('admin2', 'ADMIN', None),
        ]:
            setattr(self, name, User.objects.create_user(
                name, role=role, assigned_department=department))
        self.price = MedicinePrice.objects.create(
            name='Coartem', dosage='20/120', unit_price=Decimal('10'))

    # Records -------------------------------------------------

    def patient(self, name='Jane'):
        return Patient.objects.create(
            first_name=name, last_name='Doe',
            date_of_birth='1990-01-01', gender='F')

    def ticket(self, department=None, status='WAITING', priority=0):
        return QueueTicket.objects.create(
            visit=Visit.objects.create(patient=self.patient()),
            department=department or self.opd, status=status,
            priority=priority)

    def in_consultation(self):
        return self.ticket(status='IN_SERVICE').visit

    def lab_request(self, status='PENDING'):
        return LabRequest.objects.create(
            visit=self.in_consultation(), test_name='Blood smear',
            requested_by=self.doctor, status=status)

    def prescription(self, quantity=30):
        return pharmacy.create_prescription(self.in_consultation().pk, [{
            'medicine': 'Coartem', 'dosage': '20/120',
            'instructions': 'Twice daily', 'quantity_prescribed': quantity,
        }], self.doctor)

    def service(self, category='CONSULTATION', price='500'):
        return ServicePrice.objects.create(
            code=category, name=category.title(), category=category,
            unit_price=Decimal(price))

    def bill(self, amount='500'):
        bill = Bill.objects.create(visit=self.in_consultation())
        billing.add_service_charge(
            bill.pk, self.service(price=amount).pk, 1, self.cashier)
        return bill

    def give(self, prescription, quantity, actor=None):
        item = prescription.items.get()
        return lambda: pharmacy.dispense(
            prescription.pk, {item.pk: quantity}, '',
            actor or self.pharmacist)

    # Running things together ---------------------------------

    def hold(self, first, second):
        """Run second while first is finished but not yet committed."""

        results, pid = {}, []
        finished, release = threading.Event(), threading.Event()

        def run_first():
            try:
                with transaction.atomic():
                    results['first'] = outcome(first)
                    finished.set()
                    release.wait(WAIT)
            finally:
                finished.set()
                connection.close()

        def run_second():
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    pid.append(cursor.fetchone()[0])
                results['second'] = outcome(second)
            finally:
                connection.close()

        one = threading.Thread(target=run_first)
        two = threading.Thread(target=run_second)
        one.start()
        finished.wait(WAIT)
        two.start()
        blocked, deadline = False, time.monotonic() + WAIT

        while two.is_alive() and not blocked and time.monotonic() < deadline:
            if pid:
                with connection.cursor() as cursor:
                    cursor.execute(
                        'SELECT cardinality(pg_blocking_pids(%s))', pid)
                    blocked = cursor.fetchone()[0] > 0
            time.sleep(0.02)

        release.set()
        one.join(WAIT)
        two.join(WAIT)
        self.assertFalse(one.is_alive() or two.is_alive(), 'Still running')

        return Held(results['first'], results['second'], blocked)

    def race(self, *operations):
        """Run operations at the same moment and return their outcomes."""

        results = [None] * len(operations)
        barrier = threading.Barrier(len(operations))

        def run(index, operation):
            try:
                connection.ensure_connection()
                barrier.wait(WAIT)
                results[index] = outcome(operation)
            finally:
                connection.close()

        threads = [
            threading.Thread(target=run, args=pair)
            for pair in enumerate(operations)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(WAIT * 2)
        self.assertFalse(any(t.is_alive() for t in threads), 'Still running')

        return results

    def assertOneWins(self, held, error=ValueError):
        """The first succeeded; the second waited, then was refused."""

        self.assertNotIsInstance(held.first, Exception)
        self.assertTrue(held.blocked, 'The second did not wait for a lock')
        self.assertIsInstance(held.second, error)

    def assertBothSucceed(self, held):
        self.assertNotIsInstance(held.first, Exception)
        self.assertTrue(held.blocked, 'The second did not wait for a lock')
        self.assertNotIsInstance(held.second, Exception)

    # Pages ---------------------------------------------------

    def open_form(self, user, page, target=None, **typed):
        """Open a page and return a function that submits its form."""

        client = Client()
        client.force_login(user)
        parser = HiddenFields(target)
        parser.feed(client.get(page).content.decode())
        self.assertIn('csrfmiddlewaretoken', parser.data, 'Form not found')
        data = {**parser.data, **typed}

        return lambda: client.post(target or page, data, follow=True)

    def double_click(self, submit):
        responses = self.race(submit, submit)
        for response in responses:
            self.assertEqual(getattr(response, 'status_code', response), 200)
        return responses

    # Whole-database checks -----------------------------------

    def assertConsistent(self):
        for visit in Visit.objects.all():
            active = visit.queue_tickets.filter(status__in=ACTIVE).count()
            self.assertLessEqual(active, 1, 'Two active tickets')
            if visit.status in ('COMPLETED', 'CANCELLED'):
                self.assertEqual(active, 0, 'Finished visit still queued')
        for patient in Patient.objects.all():
            self.assertLessEqual(EmergencyCase.objects.open().filter(
                visit__patient=patient).count(), 1)
        for ticket in QueueTicket.objects.all():
            status = None
            for event in ticket.events.order_by('created_at'):
                if event.new_status:
                    if status is not None:
                        self.assertEqual(event.previous_status, status)
                    status = event.new_status
            if status is not None:
                self.assertEqual(ticket.status, status)
        for bill in Bill.objects.all():
            self.assertEqual(bill.total_charges, sum(
                i.amount for i in bill.items.all()))
            self.assertEqual(bill.total_paid, sum(
                p.amount for p in bill.payments.all()))
        for rx in Prescription.objects.all():
            for item in rx.items.all():
                self.assertEqual(item.quantity_dispensed, sum(
                    r.quantity for r in item.dispensing_records.all()))
                self.assertLessEqual(
                    item.quantity_dispensed, item.quantity_prescribed)


class RowLockTests(ConcurrencyTestCase):
    """The second action waits for the first, then sees its result."""

    def test_the_harness_detects_a_missing_lock(self):
        """Without select_for_update the same pair does not wait."""

        ticket = self.ticket()
        plain = lambda: QueueTicket.objects.get(pk=ticket.pk)
        locking = lambda: transaction.atomic(
            lambda: QueueTicket.objects.select_for_update().get(
                pk=ticket.pk))()
        self.assertFalse(self.hold(locking, plain).blocked)
        self.assertTrue(self.hold(locking, locking).blocked)

    # Queue

    def test_two_doctors_call_different_patients_in_order(self):
        old, new = self.ticket(), self.ticket()
        urgent = self.ticket(priority=2)
        held = self.hold(
            lambda: queues.call_next_ticket(self.opd.pk, self.doctor),
            lambda: queues.call_next_ticket(self.opd.pk, self.doctor2))
        self.assertBothSucceed(held)
        self.assertEqual((held.first, held.second), (urgent, old))
        new.refresh_from_db()
        self.assertEqual(new.status, 'WAITING')

    def test_last_waiting_patient_is_called_once(self):
        ticket = self.ticket()
        self.assertOneWins(self.hold(
            lambda: queues.call_next_ticket(self.opd.pk, self.doctor),
            lambda: queues.call_next_ticket(self.opd.pk, self.doctor2),
        ), queues.NoWaitingTickets)
        self.assertEqual(ticket.events.count(), 1)

    def test_each_ticket_step_happens_once(self):
        steps = {
            'start': lambda t, a: queues.start_service(t.pk, a),
            'finish': lambda t, a: queues.complete_service(t.pk, a),
        }
        for status, one, two in [
            ('CALLED', 'start', 'start'),
            ('IN_SERVICE', 'finish', 'finish'),
        ]:
            with self.subTest(one=one, two=two):
                ticket = self.ticket(self.ward, status)
                self.assertOneWins(self.hold(
                    lambda: steps[one](ticket, self.lab),
                    lambda: steps[two](ticket, self.lab2)))
                self.assertEqual(ticket.events.count(), 1)

    def test_cancelling_excludes_every_other_ticket_action(self):
        cancel = lambda t: queues.cancel_ticket(t.pk, 'Left', self.doctor)
        start = lambda t: queues.start_service(t.pk, self.doctor2)
        for status, one, two in [
            ('CALLED', cancel, start), ('CALLED', cancel, cancel),
        ]:
            ticket = self.ticket(status=status)
            self.assertOneWins(self.hold(
                lambda: one(ticket), lambda: two(ticket)))
            ticket.visit.refresh_from_db()
            self.assertEqual(ticket.visit.status, 'CANCELLED')
            self.assertEqual(ticket.events.count(), 1)
        ticket = self.ticket()
        self.assertOneWins(self.hold(
            lambda: cancel(ticket),
            lambda: queues.call_next_ticket(self.opd.pk, self.doctor2),
        ), queues.NoWaitingTickets)
        self.assertConsistent()

    def test_priority_change_and_calling_do_not_cross(self):
        routine = self.ticket(self.triage)
        raised = self.ticket(self.triage)
        raise_priority = lambda: queues.change_ticket_priority(
            raised.pk, 2, self.nurse, 'Severe pain')
        call = lambda: queues.call_next_ticket(self.triage.pk, self.manager)
        held = self.hold(raise_priority, call)
        self.assertBothSucceed(held)
        self.assertEqual(held.second, raised)
        # The other way round: a called patient's priority is settled.
        held = self.hold(call, lambda: queues.change_ticket_priority(
            routine.pk, 2, self.nurse, 'Severe pain'))
        self.assertOneWins(held)

    def test_triage_creates_one_outpatient_ticket(self):
        ticket = self.ticket(self.triage, 'IN_SERVICE')
        page = reverse('clinical:triage_assessment', args=[ticket.pk])
        typed = {'chief_complaint': 'Fever', 'priority': '1',
                 'priority_justification': 'Temperature 39'}
        held = self.hold(
            self.open_form(self.nurse, page, **typed),
            self.open_form(self.nurse2, page, **typed))
        self.assertTrue(held.blocked)
        self.assertContains(held.second, 'no longer in service')
        self.assertEqual(TriageAssessment.objects.count(), 1)
        self.assertEqual(ticket.visit.queue_tickets.filter(
            department=self.opd).count(), 1)
        self.assertConsistent()

    def test_triage_and_emergency_do_not_both_take_the_patient(self):
        ticket = self.ticket(self.triage, 'IN_SERVICE')
        submit = self.open_form(
            self.nurse,
            reverse('clinical:triage_assessment', args=[ticket.pk]),
            chief_complaint='Fever', priority='0',
            priority_justification='Stable')
        emergency = lambda: open_emergency_case(
            ticket.visit.patient_id, 'Collapse', self.nurse2)
        held = self.hold(submit, emergency)
        self.assertBothSucceed(held)
        self.assertFalse(ticket.visit.queue_tickets.filter(
            status__in=ACTIVE).exists())
        self.assertConsistent()

    def test_registration_is_serialised_for_each_patient(self):
        patient = self.patient()
        page = reverse('visit_register', args=[patient.pk])
        held = self.hold(
            self.open_form(self.reception, page, reason_for_visit='Cough'),
            self.open_form(self.admin, page, reason_for_visit='Cough'))
        self.assertTrue(held.blocked)
        self.assertContains(held.second, 'already in the Triage queue')
        self.assertEqual(patient.visits.count(), 1)
        open_case = lambda: open_emergency_case(
            patient.pk, 'Collapse', self.nurse)
        self.assertOneWins(self.hold(open_case, open_case))
        self.assertEqual(EmergencyCase.objects.count(), 1)
        self.assertConsistent()

    # Consultation and its orders

    def test_orders_cannot_slip_into_a_visit_being_completed(self):
        orders = {
            'lab': lambda v: laboratory.request_test(
                v.pk, 'Glucose', '', self.doctor2),
            'rx': lambda v: pharmacy.create_prescription(v.pk, [{
                'medicine': 'Coartem', 'dosage': '20/120',
                'instructions': 'Daily', 'quantity_prescribed': 1,
            }], self.doctor2),
        }
        for name, order in orders.items():
            with self.subTest(order=name):
                visit = self.in_consultation()
                finish = lambda: save_consultation(
                    visit.queue_tickets.get().pk, self.doctor,
                    {'diagnosis': 'Malaria'}, complete=True)
                self.assertOneWins(self.hold(finish, lambda: order(visit)))
                visit.refresh_from_db()
                self.assertEqual(visit.status, 'COMPLETED')
                # Ordered just before: the order is kept.
                visit = self.in_consultation()
                self.assertBothSucceed(
                    self.hold(lambda: order(visit), finish))
        self.assertConsistent()

    def test_emergency_closes_once_and_takes_no_late_orders(self):
        case = open_emergency_case(
            self.patient().pk, 'Collapse', self.nurse)
        close = lambda: close_case(
            case.pk, 'DISCHARGED', 'Recovered', self.doctor)
        self.assertOneWins(self.hold(close, close))
        case = open_emergency_case(
            self.patient().pk, 'Collapse', self.nurse)
        self.assertOneWins(self.hold(
            lambda: close_case(
                case.pk, 'DISCHARGED', 'Recovered', self.doctor),
            lambda: laboratory.request_test(
                case.visit_id, 'Glucose', '', self.doctor2)))

    # Laboratory

    def test_laboratory_steps_happen_once(self):
        start = lambda r, a: laboratory.start_test(r.pk, a)
        cancel = lambda r, a: laboratory.cancel_request(
            r.pk, 'Wrong test', self.doctor)
        result = lambda r, a: laboratory.record_result(
            r.pk, f'Seen by {a.username}', a)
        for status, one, two in [
            ('PENDING', start, start), ('PENDING', start, cancel),
            ('PENDING', cancel, start), ('PENDING', cancel, cancel),
            ('IN_PROGRESS', result, result),
        ]:
            request = self.lab_request(status)
            self.assertOneWins(self.hold(
                lambda: one(request, self.lab),
                lambda: two(request, self.lab2)))
        request.refresh_from_db()
        self.assertEqual(
            (request.result, request.completed_by),
            ('Seen by lab', self.lab))

    # Pharmacy and billing

    def test_medicine_is_never_given_twice(self):
        rx = self.prescription()
        self.assertOneWins(self.hold(
            self.give(rx, 30), self.give(rx, 30, self.pharmacist2)))
        self.assertEqual(DispensingRecord.objects.count(), 1)
        self.assertEqual(BillItem.objects.get().amount, Decimal('300'))
        rx = self.prescription()
        cancel = lambda: pharmacy.cancel_prescription(
            rx.pk, 'Error', self.doctor)
        self.assertOneWins(self.hold(cancel, self.give(rx, 30)))
        rx = self.prescription()
        self.assertOneWins(self.hold(self.give(rx, 10), cancel))
        self.assertConsistent()

    def test_dispensing_and_payment_keep_the_bill_right(self):
        rx = self.prescription()
        self.give(rx, 10)()
        bill = rx.visit.bill
        pay = lambda: billing.record_payment(
            bill.pk, Decimal('100'), 'CASH', self.cashier)
        self.assertBothSucceed(self.hold(self.give(rx, 20), pay))
        bill.refresh_from_db()
        self.assertEqual(
            (bill.total_charges, bill.total_paid, bill.status),
            (Decimal('300'), Decimal('100'), 'PARTIALLY_PAID'))
        self.assertConsistent()

    def test_one_balance_is_collected_once(self):
        bill = self.bill('500')
        pay = lambda cashier: lambda: billing.record_payment(
            bill.pk, Decimal('500'), 'CASH', cashier)
        self.assertOneWins(self.hold(pay(self.cashier), pay(self.cashier2)))
        self.assertEqual(Payment.objects.count(), 1)
        self.assertConsistent()

    def test_everything_is_billed_once(self):
        visit = self.in_consultation()
        both = self.hold(
            lambda: billing.open_bill(visit.pk, self.cashier),
            lambda: billing.open_bill(visit.pk, self.cashier2))
        self.assertBothSucceed(both)
        self.assertEqual(both.first, both.second)

        request = self.lab_request('COMPLETED')
        bill = billing.open_bill(request.visit_id, self.cashier)
        service = self.service('LABORATORY')
        charge = lambda actor: lambda: billing.add_service_charge(
            bill.pk, service.pk, 1, actor, lab_request_id=request.pk)
        self.assertOneWins(
            self.hold(charge(self.cashier), charge(self.cashier2)))

        MedicinePrice.objects.update(is_active=False)
        rx = self.prescription()
        self.give(rx, 10)()
        MedicinePrice.objects.update(is_active=True)
        record = DispensingRecord.objects.get()
        price = lambda actor: lambda: billing.price_dispensing(
            rx.visit.bill.pk, record.pk, self.price, actor)
        self.assertOneWins(
            self.hold(price(self.cashier), price(self.cashier2)))
        self.assertConsistent()

    # Visit closure

    def test_visit_closure_excludes_new_work(self):
        def close(visit, actor):
            return lambda: close_visit(visit.pk, 'Left behind', actor)

        def queue(visit):
            return lambda: queues.create_queue_ticket(
                visit.pk, self.triage.pk, self.admin)

        visit = Visit.objects.create(patient=self.patient())
        self.assertOneWins(self.hold(
            close(visit, self.admin), close(visit, self.admin2)))
        self.assertEqual(VisitClosure.objects.count(), 1)
        visit = Visit.objects.create(patient=self.patient())
        self.assertOneWins(
            self.hold(close(visit, self.admin), queue(visit)))
        visit = Visit.objects.create(patient=self.patient())
        self.assertOneWins(
            self.hold(queue(visit), close(visit, self.admin)))
        self.assertConsistent()


class RepeatedSubmissionTests(ConcurrencyTestCase):
    """A double click sends one page twice, at the same moment."""

    def test_part_of_a_prescription_is_given_once(self):
        rx = self.prescription()
        self.double_click(self.open_form(
            self.pharmacist, reverse('pharmacy:detail', args=[rx.pk]),
            **{f'quantity_{rx.items.get().pk}': '10',
               f'medicine_{rx.items.get().pk}': str(self.price.pk)}))
        self.assertEqual(DispensingRecord.objects.count(), 1)
        self.assertEqual(rx.visit.bill.total_charges, Decimal('100'))

    def test_two_pharmacists_with_the_same_page_open(self):
        rx = self.prescription()
        item = rx.items.get().pk
        forms = [
            self.open_form(
                user, reverse('pharmacy:detail', args=[rx.pk]),
                **{f'quantity_{item}': '10'})
            for user in (self.pharmacist, self.pharmacist2)
        ]
        self.race(*forms)
        self.assertEqual(DispensingRecord.objects.count(), 1)

    def test_orders_are_sent_once(self):
        visit = self.in_consultation()
        self.double_click(self.open_form(
            self.doctor, reverse('laboratory:request_test', args=[visit.pk]),
            test_name='Glucose', clinical_reason=''))
        self.assertEqual(LabRequest.objects.count(), 1)
        self.double_click(self.open_form(
            self.doctor, reverse('pharmacy:prescribe', args=[visit.pk]),
            **{'form-0-medicine': 'Coartem', 'form-0-dosage': '20/120',
               'form-0-instructions': 'Daily',
               'form-0-quantity_prescribed': '5'}))
        self.assertEqual(Prescription.objects.count(), 1)

    def test_one_patient_is_called(self):
        for user, page, action in [
            (self.doctor, 'queues:dashboard', 'queues:call_next'),
            (self.doctor, 'clinical:consultation_dashboard',
             'clinical:consultation_call_next'),
        ]:
            with self.subTest(page=page):
                QueueTicket.objects.update(status='CANCELLED')
                for _ in range(3):
                    self.ticket()
                self.double_click(
                    self.open_form(user, reverse(page), reverse(action)))
                self.assertEqual(
                    QueueTicket.objects.filter(status='CALLED').count(), 1)

    def test_one_priority_change_is_undone(self):
        for _ in range(2):
            queues.change_ticket_priority(
                self.ticket(self.triage).pk, 2, self.nurse, 'Severe pain')
        forms = [
            self.open_form(
                user, reverse('queues:dashboard'),
                reverse('queues:undo_priority'))
            for user in (self.manager, self.manager2)
        ]
        self.race(*forms)
        self.assertEqual(
            QueueEvent.objects.filter(event_type='UNDO').count(), 1)

    def test_one_patient_record_is_created(self):
        self.double_click(self.open_form(
            self.reception, reverse('patient_register'),
            first_name='Ann', last_name='Otieno', gender='F',
            date_of_birth='1990-01-01'))
        self.assertEqual(Patient.objects.count(), 1)

    def test_one_emergency_note_is_added(self):
        case = open_emergency_case(
            self.patient().pk, 'Collapse', self.nurse)
        self.double_click(self.open_form(
            self.nurse, reverse('emergency:detail', args=[case.pk]),
            reverse('emergency:add_note', args=[case.pk]),
            note='Airway clear'))
        self.assertEqual(
            EmergencyCaseEvent.objects.filter(event_type='NOTE').count(), 1)

    def test_one_payment_is_taken(self):
        bill = self.bill('500')
        self.double_click(self.open_form(
            self.cashier, reverse('billing:add_payment', args=[bill.pk]),
            amount='100', method='CASH'))
        self.assertEqual(Payment.objects.count(), 1)


class OutdatedPageTests(ConcurrencyTestCase):
    """Saving a page must not undo what a colleague saved meanwhile."""

    def test_consultation_notes_are_not_overwritten(self):
        ticket = self.in_consultation().queue_tickets.get()
        page = reverse('clinical:consultation', args=[ticket.pk])
        mine = self.open_form(
            self.doctor, page, action='save', history='Three days of fever')
        theirs = self.open_form(
            self.doctor2, page, action='save', history='Something else')
        mine()
        self.assertContains(theirs(), 'Something else')
        self.assertEqual(
            Consultation.objects.get().history, 'Three days of fever')

    def test_priority_is_not_lowered_from_an_old_page(self):
        ticket = self.ticket(self.triage)
        action = reverse('queues:change_priority', args=[ticket.pk])
        forms = [
            self.open_form(
                user, reverse('queues:dashboard'), action,
                priority=priority, justification='Assessed')
            for user, priority in [(self.nurse, '2'), (self.nurse2, '1')]
        ]
        for submit in forms:
            submit()
        ticket.refresh_from_db()
        self.assertEqual(ticket.priority, 2)

    def test_prices_are_not_reverted_from_an_old_page(self):
        service = self.service()
        fields = {'code': 'CONSULTATION', 'category': 'CONSULTATION',
                  'description': '', 'is_active': 'on'}
        page = reverse('billing:service_edit', args=[service.pk])
        raise_price = self.open_form(
            self.admin, page, name='Consultation', unit_price='600', **fields)
        rename = self.open_form(
            self.admin2, page, name='Renamed', unit_price='500', **fields)
        raise_price()
        rename()
        service.refresh_from_db()
        self.assertEqual(service.unit_price, Decimal('600'))

        page = reverse('pharmacy:price_edit', args=[self.price.pk])
        fields = {'name': 'Coartem', 'dosage': '20/120', 'is_active': 'on'}
        forms = [
            self.open_form(user, page, unit_price=price, **fields)
            for user, price in [(self.admin, '15'), (self.admin2, '12')]
        ]
        for submit in forms:
            submit()
        self.price.refresh_from_db()
        self.assertEqual(self.price.unit_price, Decimal('15'))

    def test_two_administrators_deactivating_a_service(self):
        service = self.service()
        forms = [
            self.open_form(
                user, reverse('billing:service_list'),
                reverse('billing:service_toggle', args=[service.pk]))
            for user in (self.admin, self.admin2)
        ]
        for submit in forms:
            submit()
        service.refresh_from_db()
        self.assertFalse(service.is_active)

    def test_same_price_added_twice_at_once_is_explained(self):
        for page, typed in [
            ('billing:service_add', {
                'code': 'NEW', 'name': 'New', 'category': 'OTHER',
                'unit_price': '50', 'is_active': 'on'}),
            ('pharmacy:price_add', {
                'name': 'Panadol', 'dosage': '500 mg', 'unit_price': '5',
                'is_active': 'on'}),
        ]:
            with self.subTest(page=page):
                held = self.hold(
                    self.open_form(self.admin, reverse(page), **typed),
                    self.open_form(self.admin2, reverse(page), **typed))
                self.assertTrue(held.blocked)
                self.assertNotIsInstance(held.second, Exception)
                self.assertContains(held.second, 'already')


class ConstraintTests(ConcurrencyTestCase):
    """PostgreSQL itself refuses, even if the code were wrong."""

    def assertRefused(self, operation):
        with self.assertRaises(IntegrityError), transaction.atomic():
            operation()

    def test_database_refuses_inconsistent_rows(self):
        ticket = self.ticket()
        self.assertRefused(lambda: QueueTicket.objects.create(
            visit=ticket.visit, department=self.triage))
        item = self.prescription(10).items.get()
        self.assertRefused(
            lambda: type(item).objects.filter(pk=item.pk).update(
                quantity_dispensed=11))
        bill = self.bill()
        bill.refresh_from_db()
        self.assertRefused(lambda: Bill.objects.create(visit=bill.visit))
        self.assertRefused(lambda: Bill.objects.filter(pk=bill.pk).update(
            total_paid=bill.total_charges + 1))


class StressTests(ConcurrencyTestCase):

    def test_many_staff_calling_patients(self):
        tickets = [self.ticket(priority=n % 3) for n in range(24)]
        staff = [self.doctor, self.doctor2] * 3

        def work(doctor):
            def run():
                called = []
                while True:
                    try:
                        called.append(queues.call_next_ticket(
                            self.opd.pk, doctor))
                    except queues.NoWaitingTickets:
                        return called
            return run

        results = self.race(*[work(doctor) for doctor in staff])
        called = sorted(
            (t for r in results for t in r), key=lambda t: t.called_at)
        expected = sorted(tickets, key=lambda t: (-t.priority, t.created_at))
        self.assertEqual(called, expected)
        self.assertEqual(
            QueueEvent.objects.filter(event_type='CALLED').count(), 24)

    def test_mixed_work_neither_deadlocks_nor_corrupts(self):
        """Random actions on the same few patients, from every module."""

        patients = [self.patient() for _ in range(4)]
        rules = (ValueError, PermissionError, queues.NoWaitingTickets)

        def pick(rng, queryset):
            rows = list(queryset)
            return rng.choice(rows) if rows else None

        def act(rng):
            patient = rng.choice(patients)
            ticket = pick(rng, QueueTicket.objects.filter(
                status__in=ACTIVE).select_related('department'))
            kind = rng.randrange(10)
            if kind == 0:
                with transaction.atomic():
                    visit = Visit.objects.create(patient=patient)
                    queues.create_queue_ticket(
                        visit.pk, self.triage.pk, self.reception)
            elif kind == 1:
                open_emergency_case(patient.pk, 'Collapse', self.nurse)
            elif kind == 2:
                case = pick(rng, EmergencyCase.objects.open())
                if case:
                    close_case(case.pk, 'DISCHARGED', 'Well', self.doctor)
            elif kind == 3:
                queues.call_next_ticket(self.triage.pk, self.manager)
            elif kind == 4:
                queues.call_next_ticket(self.opd.pk, self.doctor)
            elif kind == 5:
                rx = pick(rng, Prescription.objects.exclude(
                    status='CANCELLED'))
                if rx:
                    self.give(rx, 1)()
            elif kind == 6:
                bill = pick(rng, Bill.objects.all())
                if bill:
                    billing.record_payment(
                        bill.pk, Decimal('5'), 'CASH', self.cashier)
            elif ticket is None:
                return
            elif kind == 7:
                queues.cancel_ticket(ticket.pk, 'Left', self.admin)
            elif ticket.status == 'CALLED':
                queues.start_service(ticket.pk, (
                    self.nurse if ticket.department_id == self.triage.pk
                    else self.doctor))
            elif ticket.department_id == self.triage.pk:
                with transaction.atomic():
                    list(Department.objects.select_for_update().order_by(
                        'pk'))
                    TriageAssessment.objects.get_or_create(
                        visit_id=ticket.visit_id, defaults={
                            'chief_complaint': 'Fever',
                            'assessed_by': self.nurse, 'is_completed': True,
                            'completed_at': ticket.created_at})
                    queues.complete_service(ticket.pk, self.nurse)
            elif kind == 8:
                pharmacy.create_prescription(ticket.visit_id, [{
                    'medicine': 'Coartem', 'dosage': '20/120',
                    'instructions': 'Daily', 'quantity_prescribed': 3,
                }], self.doctor)
            else:
                save_consultation(
                    ticket.pk, self.doctor, {'diagnosis': 'Malaria'},
                    complete=rng.random() < 0.5)

        def work(seed):
            def run():
                rng, done = random.Random(seed), 0
                for _ in range(40):
                    try:
                        act(rng)
                        done += 1
                    except rules:
                        pass
                return done
            return run

        results = self.race(*[work(seed) for seed in range(6)])
        for result in results:
            self.assertIsInstance(result, int, repr(result))
        self.assertGreater(sum(results), 50)
        self.assertConsistent()
