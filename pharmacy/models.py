import uuid
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models.functions import Lower

from queues.cancellation import CancellationDetails


class MedicinePrice(models.Model):
    """Price per unit of a medicine, maintained by administrators."""

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    name = models.CharField('medicine', max_length=200)
    dosage = models.CharField('dosage and form', max_length=100)

    unit_price = models.DecimalField(
        'price per unit (KES)',
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
    )

    is_active = models.BooleanField('active', default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name', 'dosage']
        constraints = [
            models.UniqueConstraint(
                Lower('name'), Lower('dosage'),
                name='unique_medicine_price',
                violation_error_message=(
                    'This medicine and dosage already has a price.'
                ),
            ),
            models.CheckConstraint(
                condition=models.Q(unit_price__gt=0),
                name='medicine_price_positive',
            ),
        ]

    def __str__(self):
        return f"{self.name} {self.dosage} (KES {self.unit_price:,.2f})"


class Prescription(CancellationDetails):
    """Medicines prescribed together by a doctor during a visit."""

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        PARTIAL = 'PARTIAL', 'Partially Dispensed'
        DISPENSED = 'DISPENSED', 'Fully Dispensed'
        CANCELLED = 'CANCELLED', 'Cancelled'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    prescription_number = models.CharField(
        max_length=20,
        unique=True,
        editable=False,
    )

    visit = models.ForeignKey(
        'patients.Visit',
        on_delete=models.PROTECT,
        related_name='prescriptions',
    )

    prescribed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='prescriptions_written',
    )
    prescribed_at = models.DateTimeField(auto_now_add=True)

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )

    # Set when the last outstanding quantity is handed over.
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['prescribed_at']

    def save(self, *args, **kwargs):
        if not self.prescription_number:
            self.prescription_number = (
                f"RX-{uuid.uuid4().hex[:10].upper()}"
            )

        super().save(*args, **kwargs)

    def __str__(self):
        return self.prescription_number


class PrescriptionItem(models.Model):
    """One prescribed medicine and how much has been handed over."""

    prescription = models.ForeignKey(
        Prescription,
        on_delete=models.PROTECT,
        related_name='items',
    )

    medicine = models.CharField(max_length=200)
    dosage = models.CharField(max_length=100)
    instructions = models.CharField(max_length=300)

    quantity_prescribed = models.PositiveIntegerField(
        'quantity',
        validators=[MinValueValidator(1)],
    )

    # Running total of this item's dispensing records.
    quantity_dispensed = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['id']
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    quantity_dispensed__lte=models.F('quantity_prescribed'),
                ),
                name='not_dispensed_beyond_prescription',
            ),
        ]

    @property
    def quantity_remaining(self):
        return self.quantity_prescribed - self.quantity_dispensed

    def __str__(self):
        return f"{self.medicine} {self.dosage}"


class DispensingRecord(models.Model):
    """One hand-over of medicine to the patient. Never edited."""

    item = models.ForeignKey(
        PrescriptionItem,
        on_delete=models.PROTECT,
        related_name='dispensing_records',
    )

    quantity = models.PositiveIntegerField()

    # Price when the medicine was handed over. Empty when the medicine
    # was not on the price list; the cashier then matches it to a price.
    medicine_price = models.ForeignKey(
        MedicinePrice,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='dispensing_records',
    )
    unit_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
    )

    note = models.CharField(max_length=300, blank=True)

    dispensed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='dispensing_records',
    )
    dispensed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-dispensed_at', '-id']

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Dispensing records cannot be modified.")

        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Dispensing records cannot be deleted.")

    def __str__(self):
        return f"{self.quantity} x {self.item}"
