"""Fill an empty demonstration database with staff, prices and patients."""

import secrets
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from accounts.models import User
from audit.activity import Action, record
from billing import services as billing
from billing.models import ServicePrice
from clinical.models import TriageAssessment
from clinical.services import save_consultation
from emergency import services as emergency
from laboratory import services as laboratory
from patients.models import Patient, Visit
from pharmacy import services as pharmacy
from pharmacy.models import MedicinePrice
from queues import services as queues
from queues.models import Department


STAFF = [
    ('admin', 'Grace', 'Mwangi', 'ADMIN', None),
    ('reception', 'Peter', 'Otieno', 'RECEPTIONIST', 'TRIAGE'),
    ('nurse', 'Mary', 'Wanjiku', 'NURSE', 'TRIAGE'),
    ('doctor', 'Daniel', 'Kiprop', 'DOCTOR', 'OPD'),
    ('doctor2', 'Amina', 'Hassan', 'DOCTOR', 'OPD'),
    ('laboratory', 'James', 'Mutua', 'LABORATORY', 'LAB'),
    ('pharmacist', 'Lucy', 'Achieng', 'PHARMACIST', 'PHARM'),
    ('cashier', 'Brian', 'Njoroge', 'CASHIER', None),
    ('manager', 'Esther', 'Chebet', 'QUEUE_MANAGER', 'TRIAGE'),
    ('auditor', 'Samuel', 'Barasa', 'AUDITOR', None),
]


class Command(BaseCommand):
    help = (
        'Create sample staff, prices and patients in an empty '
        'demonstration database. Refuses to run on any other database.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--password',
            help='Password for every demo account. Generated if left out.',
        )

    def handle(self, *args, **options):
        name = str(connection.settings_dict['NAME'])

        if not (
            getattr(settings, 'IS_DEMO', False) or name.endswith('_demo')
        ):
            raise CommandError(
                'This is not a demonstration database, so nothing was '
                'done. Use --settings=config.demo_settings.'
            )

        if User.objects.exists() or Patient.objects.exists():
            raise CommandError(
                'This database already holds records, so nothing was done.'
            )

        password = options['password'] or secrets.token_urlsafe(9)

        try:
            validate_password(password)
        except ValidationError as error:
            raise CommandError(' '.join(error.messages))

        with transaction.atomic():
            self.create_staff(password)
            self.create_prices()
            self.create_patients()

        self.stdout.write(self.style.SUCCESS('Demonstration data created.'))
        self.stdout.write(f'Password for every account: {password}')

        for username, _, _, role, _ in STAFF:
            self.stdout.write(f'  {username:12} {User.Role(role).label}')

    # Setting up ----------------------------------------------

    def create_staff(self, password):
        self.departments = {
            code: Department.objects.create(code=code, name=name)
            for code, name in [
                ('TRIAGE', 'Triage'),
                ('OPD', 'General Outpatient'),
                ('LAB', 'Laboratory'),
                ('PHARM', 'Pharmacy'),
            ]
        }
        self.staff = {}

        for username, first, last, role, department in STAFF:
            self.staff[username] = User.objects.create_user(
                username,
                password=password,
                first_name=first,
                last_name=last,
                role=role,
                assigned_department=self.departments.get(department),
                is_staff=role == 'ADMIN',
                is_superuser=role == 'ADMIN',
            )

    def create_prices(self):
        for code, name, category, price in [
            ('CONS-01', 'General Consultation', 'CONSULTATION', '500'),
            ('LAB-01', 'Full Blood Count', 'LABORATORY', '800'),
            ('LAB-02', 'Malaria Smear', 'LABORATORY', '300'),
            ('PROC-01', 'Wound Dressing', 'PROCEDURE', '450'),
            ('OTH-01', 'Medical Report', 'OTHER', '1000'),
        ]:
            service = ServicePrice.objects.create(
                code=code, name=name, category=category,
                unit_price=Decimal(price))
            setattr(self, category.lower(), service)

        for name, dosage, price in [
            ('Artemether-lumefantrine', '20/120 mg tablet', '15'),
            ('Paracetamol', '500 mg tablet', '3'),
            ('Amoxicillin', '500 mg capsule', '12'),
        ]:
            MedicinePrice.objects.create(
                name=name, dosage=dosage, unit_price=Decimal(price))

    # One patient at a time, through the real workflow --------

    def register(self, first, last, gender, born, reason=None):
        patient = Patient.objects.create(
            first_name=first, last_name=last, gender=gender,
            date_of_birth=born,
            phone_number=f'0700 {100 + Patient.objects.count()} 000')
        record(
            Action.PATIENT_REGISTERED, self.staff['reception'],
            subject=patient.patient_number, patient=patient)

        if reason is None:
            return patient

        visit = Visit.objects.create(
            patient=patient, reason_for_visit=reason,
            registered_by=self.staff['reception'])

        return queues.create_queue_ticket(
            visit.pk, self.departments['TRIAGE'].pk,
            self.staff['reception'])

    def call(self, department, actor):
        return queues.call_next_ticket(
            self.departments[department].pk, self.staff[actor])

    def triage(self, complaint, priority=0, why='Stable on arrival'):
        nurse = self.staff['nurse']
        ticket = self.call('TRIAGE', 'reception')
        queues.start_service(ticket.pk, nurse)
        queues.change_ticket_priority(ticket.pk, priority, nurse, why)
        TriageAssessment.objects.create(
            visit=ticket.visit, assessed_by=nurse,
            chief_complaint=complaint, temperature_c=Decimal('37.8'),
            systolic_bp=122, diastolic_bp=78, pulse_bpm=88,
            priority=priority, priority_justification=why,
            is_completed=True, completed_at=timezone.now())
        queues.complete_service(ticket.pk, nurse)

        return ticket.visit

    def consult(self, **notes):
        ticket = self.call('OPD', 'doctor')
        queues.start_service(ticket.pk, self.staff['doctor'])
        save_consultation(ticket.pk, self.staff['doctor'], notes)

        return ticket

    def finish(self, ticket, **notes):
        save_consultation(
            ticket.pk, self.staff['doctor'], notes, complete=True)

    def create_patients(self):
        doctor, cashier = self.staff['doctor'], self.staff['cashier']
        technician = self.staff['laboratory']

        # Seen, tested, treated, charged and part paid.
        self.register('Jane', 'Wambui', 'F', date(1990, 4, 12), 'Fever')
        visit = self.triage('Fever for three days', 1, 'High temperature')
        ticket = self.consult(history='Fever and chills')
        test = laboratory.request_test(
            visit.pk, 'Malaria Smear', 'Suspected malaria', doctor)
        laboratory.start_test(test.pk, technician)
        laboratory.record_result(test.pk, 'Parasites seen', technician)
        prescription = pharmacy.create_prescription(visit.pk, [{
            'medicine': 'Artemether-lumefantrine',
            'dosage': '20/120 mg tablet',
            'instructions': '4 tablets twice daily for 3 days',
            'quantity_prescribed': 24,
        }], doctor)
        self.finish(
            ticket, history='Fever and chills', diagnosis='Malaria',
            treatment_plan='Artemether-lumefantrine for 3 days')
        pharmacy.dispense(
            prescription.pk, {prescription.items.get().pk: 12},
            'Balance tomorrow', self.staff['pharmacist'])
        bill = billing.open_bill(visit.pk, cashier)
        billing.add_service_charge(
            bill.pk, self.consultation.pk, 1, cashier)
        billing.add_service_charge(
            bill.pk, ServicePrice.objects.get(code='LAB-02').pk, 1,
            cashier, lab_request_id=test.pk)
        billing.record_payment(bill.pk, Decimal('600'), 'CASH', cashier)

        # Seen, but the cashier still has to charge the consultation.
        self.register('Ali', 'Mohamed', 'M', date(1984, 9, 2), 'Back pain')
        self.triage('Lower back pain')
        self.finish(self.consult(), diagnosis='Muscle strain')

        # Left before being seen.
        ticket = self.register(
            'Paul', 'Kamau', 'M', date(2001, 1, 30), 'Headache')
        queues.cancel_ticket(
            ticket.pk, 'Patient left without waiting',
            self.staff['manager'])

        # With the doctor now, waiting for a result.
        self.register('Ruth', 'Adhiambo', 'F', date(1975, 7, 21), 'Fatigue')
        visit = self.triage('Tiredness for a month')
        self.consult(history='Tired for a month')
        laboratory.request_test(
            visit.pk, 'Full Blood Count', 'Possible anaemia', doctor)

        # Waiting for a doctor. The urgent patient arrived last.
        for first, last, complaint, priority, why in [
            ('John', 'Mwita', 'Cough', 0, 'Stable on arrival'),
            ('Faith', 'Njeri', 'Chest pain', 2, 'Chest pain with sweating'),
        ]:
            self.register(first, last, 'O', date(1968, 3, 3), complaint)
            self.triage(complaint, priority, why)

        # An emergency, outside the ordinary queues.
        patient = self.register('Kevin', 'Omondi', 'M', date(1995, 12, 5))
        case = emergency.open_emergency_case(
            patient.pk, 'Road accident, leg injury',
            self.staff['reception'])
        emergency.change_case_status(case.pk, 'IN_TREATMENT', doctor)
        emergency.add_case_note(case.pk, 'Bleeding controlled', doctor)

        # Waiting for triage.
        for first, last in [('Mercy', 'Cherono'), ('Joseph', 'Maina')]:
            self.register(first, last, 'U', date(1999, 6, 15), 'Check-up')
