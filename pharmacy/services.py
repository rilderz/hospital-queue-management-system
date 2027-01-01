from django.db import transaction
from django.utils import timezone

from audit.submissions import claim_submission
from billing.services import charge_dispensing
from clinical.services import is_under_doctor_care
from patients.models import Visit
from queues.cancellation import clean_reason, require_cancellable
from queues.services import require_role

from .models import (
    DispensingRecord,
    MedicinePrice,
    Prescription,
    PrescriptionItem,
)


# Catches typing mistakes only. It is not a clinical limit.
MAX_QUANTITY = 10000


@transaction.atomic
def create_prescription(visit_id, items, actor=None, submission_key=None):
    """
    Prescribe one or more medicines for the visit being treated.

    items is a list of dicts with medicine, dosage, instructions and
    quantity_prescribed.
    """

    require_role(actor, ['DOCTOR'], 'prescribe medicines')

    if not items:
        raise ValueError("Add at least one medicine.")

    claim_submission(submission_key, actor)

    # Closing a visit takes this same lock, so a prescription cannot
    # slip in while the visit is being completed.
    visit = (
        Visit.objects
        .select_for_update()
        .filter(pk=visit_id)
        .first()
    )

    if visit is None:
        raise ValueError("The patient visit does not exist.")

    if not is_under_doctor_care(visit, actor):
        raise ValueError(
            "Medicines can only be prescribed while the patient is in "
            "an OPD consultation or has an open emergency case."
        )

    prescription = Prescription.objects.create(
        visit=visit, prescribed_by=actor,
    )

    for item in items:
        if not 1 <= item['quantity_prescribed'] <= MAX_QUANTITY:
            raise ValueError(
                f"Each quantity must be between 1 and {MAX_QUANTITY:,}."
            )

        PrescriptionItem.objects.create(
            prescription=prescription,
            medicine=item['medicine'],
            dosage=item['dosage'],
            instructions=item['instructions'],
            quantity_prescribed=item['quantity_prescribed'],
        )

    return prescription


def get_locked_prescription(prescription_id):
    prescription = (
        Prescription.objects
        .select_for_update()
        .filter(pk=prescription_id)
        .first()
    )

    if prescription is None:
        raise ValueError("The prescription does not exist.")

    return prescription


def match_medicine(item):
    """Find the price-list entry with the prescribed name and dosage."""

    return MedicinePrice.objects.filter(
        name__iexact=item.medicine.strip(),
        dosage__iexact=item.dosage.strip(),
        is_active=True,
    ).first()


@transaction.atomic
def dispense(
    prescription_id, quantities, note='', actor=None, medicines=None,
    seen_dispensed=None,
):
    """
    Record medicines handed over.

    quantities maps prescription item ids to the amount given now.
    medicines optionally maps them to the MedicinePrice supplied, or to
    None when it is not on the price list. Unmapped items are matched
    by name. Each hand-over is charged to the visit's bill.
    seen_dispensed maps them to the amount already given when the page
    was opened, so one page cannot hand over the same medicine twice.
    Allowed after the visit closes, because patients normally collect
    their medicines after seeing the doctor.
    """

    require_role(actor, ['PHARMACIST'], 'dispense medicines')

    prescription = get_locked_prescription(prescription_id)

    if prescription.status not in [
        Prescription.Status.PENDING,
        Prescription.Status.PARTIAL,
    ]:
        raise ValueError(
            "This prescription has already been fully dispensed or "
            "cancelled."
        )

    # The prescription lock protects its items as well.
    items = {item.pk: item for item in prescription.items.all()}
    quantities = {
        item_id: quantity
        for item_id, quantity in quantities.items() if quantity
    }

    if not quantities:
        raise ValueError("Enter the quantity given for a medicine.")

    for item_id, quantity in quantities.items():
        item = items.get(item_id)

        if item is None:
            raise ValueError(
                "That medicine is not on this prescription."
            )

        seen = (seen_dispensed or {}).get(item_id)

        if seen is not None and seen != item.quantity_dispensed:
            raise ValueError(
                f"{item.medicine} has been given to this patient since "
                f"you opened the page. Nothing was recorded this time. "
                f"Check the dispensing history."
            )

        if quantity < 0 or quantity > item.quantity_remaining:
            raise ValueError(
                f"Only {item.quantity_remaining} of {item.medicine} "
                f"remain to be dispensed."
            )

        item.quantity_dispensed += quantity
        item.save(update_fields=['quantity_dispensed'])

        if medicines is not None and item_id in medicines:
            medicine = medicines[item_id]
        else:
            medicine = match_medicine(item)

        record = DispensingRecord.objects.create(
            item=item,
            quantity=quantity,
            medicine_price=medicine,
            unit_price=medicine.unit_price if medicine else None,
            note=note.strip(),
            dispensed_by=actor,
        )
        charge_dispensing(record, actor)

    if any(item.quantity_remaining for item in items.values()):
        prescription.status = Prescription.Status.PARTIAL
    else:
        prescription.status = Prescription.Status.DISPENSED
        prescription.completed_at = timezone.now()

    prescription.save(update_fields=['status', 'completed_at'])

    return prescription


@transaction.atomic
def cancel_prescription(prescription_id, reason, actor=None):
    """Withdraw a prescription before anything has been dispensed."""

    require_role(actor, ['DOCTOR'], 'cancel prescriptions')

    reason = clean_reason(reason, 'prescription')
    prescription = get_locked_prescription(prescription_id)

    if prescription.prescribed_by_id != actor.pk:
        raise PermissionError(
            "Only the prescribing doctor can cancel this prescription."
        )

    require_cancellable(
        prescription, 'prescription', [Prescription.Status.PENDING]
    )
    prescription.mark_cancelled(reason, actor)

    return prescription
