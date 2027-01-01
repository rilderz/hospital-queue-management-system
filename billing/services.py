from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from laboratory.models import LabRequest
from patients.models import Visit
from pharmacy.models import DispensingRecord
from queues.services import require_role

from .models import Bill, BillItem, Payment, ServicePrice


CENT = Decimal('0.01')
MAX_AMOUNT = Decimal('999999999.99')

# Once the laboratory starts a test it can no longer be cancelled.
CHARGEABLE_LAB_STATUSES = [
    LabRequest.Status.IN_PROGRESS,
    LabRequest.Status.COMPLETED,
]


# How long a consultation without a charge stays on the cashier's list.
# Free consultations drop off it by themselves.
CONSULTATION_REMINDER_DAYS = 30


class DuplicateSubmission(ValueError):
    """A form was sent twice. Carries what the first one recorded."""

    def __init__(self, record):
        self.record = record
        super().__init__(
            f"This form was already submitted and {record} was recorded. "
            f"Nothing was added this time."
        )


# ============================================================
# BILLS
# ============================================================

def get_locked_bill_for_visit(visit_id, actor):
    """Return the visit's only bill, locked, creating it if needed."""

    # The visit lock stops two people creating a bill at once.
    visit = (
        Visit.objects
        .select_for_update()
        .filter(pk=visit_id)
        .first()
    )

    if visit is None:
        raise ValueError("The patient visit does not exist.")

    bill = Bill.objects.select_for_update().filter(visit=visit).first()

    return bill or Bill.objects.create(visit=visit, created_by=actor)


@transaction.atomic
def open_bill(visit_id, actor=None):
    """Open the bill for a visit, whether or not the visit has closed."""

    require_role(actor, ['CASHIER'], 'create bills')

    return get_locked_bill_for_visit(visit_id, actor)


def get_locked_bill(bill_id):
    bill = (
        Bill.objects.select_for_update().filter(pk=bill_id).first()
    )

    if bill is None:
        raise ValueError("The bill does not exist.")

    return bill


def refresh_totals(bill):
    """Recalculate a locked bill from its charges and payments."""

    bill.total_charges = sum(
        bill.items.values_list('amount', flat=True), Decimal('0.00')
    )
    bill.total_paid = sum(
        bill.payments.values_list('amount', flat=True), Decimal('0.00')
    )

    if bill.total_paid <= 0:
        bill.status = Bill.Status.UNPAID
    elif bill.total_paid < bill.total_charges:
        bill.status = Bill.Status.PARTIALLY_PAID
    else:
        bill.status = Bill.Status.PAID

    bill.save(update_fields=[
        'total_charges', 'total_paid', 'status', 'updated_at',
    ])


# ============================================================
# CHARGES
# ============================================================

def add_item(bill, description, quantity, unit_price, actor, **links):
    """Add a charge to a locked bill and update its totals."""

    if (
        isinstance(quantity, bool)
        or not isinstance(quantity, int)
        or quantity < 1
    ):
        raise ValueError("The quantity must be a whole number above zero.")

    if not isinstance(unit_price, Decimal) or unit_price <= 0:
        raise ValueError("The price is not valid.")

    amount = (unit_price * quantity).quantize(CENT)

    if amount > MAX_AMOUNT:
        raise ValueError("The charge is too large. Check the quantity.")

    item = BillItem.objects.create(
        bill=bill,
        description=description,
        quantity=quantity,
        unit_price=unit_price,
        amount=amount,
        added_by=actor,
        **links,
    )
    refresh_totals(bill)

    return item


@transaction.atomic
def add_service_charge(
    bill_id,
    service_id,
    quantity,
    actor=None,
    expected_price=None,
    submission_key=None,
    lab_request_id=None,
):
    """
    Charge a catalogue service, optionally for a laboratory request.

    expected_price is what the cashier was shown; the charge is refused
    if the catalogue has changed since. Repeating a submission_key
    raises DuplicateSubmission instead of charging again.
    """

    require_role(actor, ['CASHIER'], 'add charges')

    bill = get_locked_bill(bill_id)

    if submission_key is not None:
        existing = bill.items.filter(submission_key=submission_key).first()

        if existing is not None:
            raise DuplicateSubmission(existing)

    service = ServicePrice.objects.filter(pk=service_id).first()

    if service is None or not service.is_active:
        raise ValueError("That service is not available for charging.")

    if expected_price is not None and service.unit_price != expected_price:
        raise ValueError(
            f"The price of {service.name} has changed to KES "
            f"{service.unit_price:,.2f}. Review the charge again."
        )

    description = service.name
    is_laboratory = service.category == ServicePrice.Category.LABORATORY

    if is_laboratory != (lab_request_id is not None):
        raise ValueError(
            "Laboratory services must be charged against a laboratory "
            "test on the patient's bill."
        )

    if lab_request_id is not None:
        lab_request = LabRequest.objects.filter(
            pk=lab_request_id, visit_id=bill.visit_id,
        ).first()

        if lab_request is None:
            raise ValueError("That test does not belong to this visit.")

        if lab_request.status not in CHARGEABLE_LAB_STATUSES:
            raise ValueError(
                "Only tests the laboratory has started can be charged."
            )

        if BillItem.objects.filter(lab_request=lab_request).exists():
            raise ValueError("That test has already been charged.")

        if quantity != 1:
            raise ValueError("Each laboratory test is charged once.")

        description = f"{service.name} ({lab_request.request_number})"

    return add_item(
        bill,
        description,
        quantity,
        service.unit_price,
        actor,
        service=service,
        lab_request_id=lab_request_id,
        submission_key=submission_key,
    )


def charge_dispensing(record, actor):
    """
    Charge medicine that was just handed over.

    Called by the pharmacy inside its dispensing transaction, so the
    medicine and its charge are saved together. Works after the visit
    has closed. Without a captured price only the bill is opened, and
    the cashier sees the medicine listed there as awaiting a price.
    """

    bill = get_locked_bill_for_visit(
        record.item.prescription.visit_id, actor
    )

    if record.unit_price is None:
        return None

    return add_item(
        bill,
        str(record.item),
        record.quantity,
        record.unit_price,
        actor,
        dispensing_record=record,
    )


@transaction.atomic
def price_dispensing(bill_id, record_id, medicine, actor=None):
    """Charge an unpriced hand-over at a price-list price."""

    require_role(actor, ['CASHIER'], 'add charges')

    bill = get_locked_bill(bill_id)
    record = (
        DispensingRecord.objects
        .select_related('item')
        .filter(
            pk=record_id,
            item__prescription__visit_id=bill.visit_id,
        )
        .first()
    )

    if record is None:
        raise ValueError("That medicine does not belong to this bill.")

    if BillItem.objects.filter(dispensing_record=record).exists():
        raise ValueError("That medicine has already been charged.")

    if record.unit_price is None and not medicine.is_active:
        raise ValueError("That medicine price is not active.")

    return add_item(
        bill,
        str(record.item),
        record.quantity,
        record.unit_price or medicine.unit_price,
        actor,
        dispensing_record=record,
    )


def get_uncharged_tests():
    return LabRequest.objects.filter(
        status__in=CHARGEABLE_LAB_STATUSES,
        bill_item__isnull=True,
    )


def get_uncharged_medicines():
    return DispensingRecord.objects.filter(bill_item__isnull=True)


def get_visits_awaiting_charges():
    """Visits with tests or medicines that are not on a bill yet."""

    return Visit.objects.filter(
        Q(Exists(get_uncharged_tests().filter(visit=OuterRef('pk'))))
        | Q(Exists(get_uncharged_medicines().filter(
            item__prescription__visit=OuterRef('pk'),
        )))
    )


def get_uncharged_consultations():
    """Visits a doctor recently completed without a consultation charge."""

    category = ServicePrice.Category.CONSULTATION

    if not ServicePrice.objects.filter(
        category=category, is_active=True,
    ).exists():
        return Visit.objects.none()

    return Visit.objects.filter(
        ~Exists(BillItem.objects.filter(
            bill__visit=OuterRef('pk'), service__category=category,
        )),
        status=Visit.Status.COMPLETED,
        consultation__isnull=False,
        completed_at__gte=(
            timezone.now() - timedelta(days=CONSULTATION_REMINDER_DAYS)
        ),
    )


# ============================================================
# PAYMENTS
# ============================================================

@transaction.atomic
def record_payment(
    bill_id,
    amount,
    method,
    actor=None,
    reference='',
    notes='',
    submission_key=None,
):
    """
    Record money received and return the payment with its receipt.

    Repeating a submission_key raises DuplicateSubmission, so a double
    click never records a payment twice.
    """

    require_role(actor, ['CASHIER'], 'record payments')

    # Payments on one bill run one at a time, so two cashiers cannot
    # both collect the same balance.
    bill = get_locked_bill(bill_id)

    if submission_key is not None:
        existing = bill.payments.filter(
            submission_key=submission_key
        ).first()

        if existing is not None:
            raise DuplicateSubmission(existing)

    if isinstance(amount, float):
        raise ValueError("The payment amount is not valid.")

    try:
        amount = Decimal(amount)
        is_valid = (
            amount.is_finite() and amount == amount.quantize(CENT)
        )
    except (InvalidOperation, TypeError, ValueError):
        is_valid = False

    if not is_valid:
        raise ValueError("The payment amount is not valid.")

    if amount <= 0:
        raise ValueError("The payment must be more than zero.")

    if amount > bill.balance:
        raise ValueError(
            f"The payment is more than the outstanding balance of "
            f"KES {bill.balance:,.2f}."
        )

    if method not in Payment.Method.values:
        raise ValueError("Select a valid payment method.")

    reference = reference.strip()

    if method != Payment.Method.CASH and not reference:
        raise ValueError(
            "Enter the transaction reference for this payment method."
        )

    payment = Payment.objects.create(
        bill=bill,
        amount=amount,
        method=method,
        reference=reference,
        notes=notes.strip(),
        bill_total=bill.total_charges,
        previously_paid=bill.total_paid,
        submission_key=submission_key,
        received_by=actor,
    )
    refresh_totals(bill)

    return payment
