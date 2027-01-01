import uuid
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models


class ServicePrice(models.Model):
    """A billable hospital service, maintained by administrators."""

    class Category(models.TextChoices):
        CONSULTATION = 'CONSULTATION', 'Consultation'
        LABORATORY = 'LABORATORY', 'Laboratory'
        PROCEDURE = 'PROCEDURE', 'Procedures'
        OTHER = 'OTHER', 'Other Hospital Services'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    # Stored in capitals, so codes are unique whatever case is typed.
    code = models.CharField('service code', max_length=20, unique=True)
    name = models.CharField('service name', max_length=200)
    description = models.TextField(blank=True)

    category = models.CharField(
        max_length=20,
        choices=Category.choices,
    )

    unit_price = models.DecimalField(
        'unit price (KES)',
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
    )

    is_active = models.BooleanField('active', default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['category', 'name']
        constraints = [
            models.CheckConstraint(
                condition=models.Q(unit_price__gt=0),
                name='service_price_positive',
            ),
        ]

    def clean(self):
        super().clean()
        self.code = self.code.strip().upper()

    def save(self, *args, **kwargs):
        self.code = self.code.strip().upper()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.code} - {self.name} (KES {self.unit_price:,.2f})"


class Bill(models.Model):
    """
    The single bill for a visit.

    The patient is always reached through the visit, so the two can
    never disagree. Totals are recalculated by billing.services whenever
    a charge or payment is added.
    """

    class Status(models.TextChoices):
        UNPAID = 'UNPAID', 'Unpaid'
        PARTIALLY_PAID = 'PARTIALLY_PAID', 'Partially Paid'
        PAID = 'PAID', 'Paid'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    bill_number = models.CharField(
        max_length=20,
        unique=True,
        editable=False,
    )

    visit = models.OneToOneField(
        'patients.Visit',
        on_delete=models.PROTECT,
        related_name='bill',
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='bills_created',
    )

    total_charges = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal('0.00'),
    )
    total_paid = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal('0.00'),
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.UNPAID,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(
                fields=['status', '-created_at'],
                name='bill_status_idx',
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(total_paid__gte=0)
                    & models.Q(total_paid__lte=models.F('total_charges'))
                ),
                name='bill_not_overpaid',
            ),
        ]

    @property
    def patient(self):
        return self.visit.patient

    @property
    def balance(self):
        return self.total_charges - self.total_paid

    def save(self, *args, **kwargs):
        if not self.bill_number:
            self.bill_number = f"BILL-{uuid.uuid4().hex[:10].upper()}"

        super().save(*args, **kwargs)

    def __str__(self):
        return self.bill_number


class PermanentRecord(models.Model):
    """Financial history: rows are added, never edited or deleted."""

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Financial records cannot be modified.")

        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Financial records cannot be deleted.")


class BillItem(PermanentRecord):
    """One charge, keeping the price that applied when it was added."""

    bill = models.ForeignKey(
        Bill,
        on_delete=models.PROTECT,
        related_name='items',
    )

    description = models.CharField(max_length=320)

    service = models.ForeignKey(
        ServicePrice,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='bill_items',
    )

    # One-to-one links: a test or a hand-over is charged at most once.
    lab_request = models.OneToOneField(
        'laboratory.LabRequest',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='bill_item',
    )
    dispensing_record = models.OneToOneField(
        'pharmacy.DispensingRecord',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='bill_item',
    )

    quantity = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    amount = models.DecimalField(max_digits=14, decimal_places=2)

    # Identifies one submission of the charge form.
    submission_key = models.UUIDField(
        null=True, blank=True, unique=True, editable=False,
    )

    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='bill_items_added',
    )
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['added_at', 'id']
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(quantity__gt=0) & models.Q(unit_price__gt=0)
                ),
                name='bill_item_amounts_positive',
            ),
        ]

    def __str__(self):
        return f"{self.quantity} x {self.description}"


class Payment(PermanentRecord):
    """Money received against a bill, with its receipt details."""

    class Method(models.TextChoices):
        CASH = 'CASH', 'Cash'
        MPESA = 'MPESA', 'M-PESA'
        CARD = 'CARD', 'Card'
        BANK_TRANSFER = 'BANK_TRANSFER', 'Bank Transfer'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    receipt_number = models.CharField(
        max_length=20,
        unique=True,
        editable=False,
    )

    bill = models.ForeignKey(
        Bill,
        on_delete=models.PROTECT,
        related_name='payments',
    )

    amount = models.DecimalField(max_digits=14, decimal_places=2)
    method = models.CharField(max_length=20, choices=Method.choices)
    reference = models.CharField(max_length=100, blank=True)
    notes = models.CharField(max_length=300, blank=True)

    # The bill as it stood, so a reprinted receipt never changes.
    bill_total = models.DecimalField(max_digits=14, decimal_places=2)
    previously_paid = models.DecimalField(max_digits=14, decimal_places=2)

    # Identifies one submission of the payment form.
    submission_key = models.UUIDField(
        null=True, blank=True, unique=True, editable=False,
    )

    # Deactivate cashiers who leave; their receipts must keep a name.
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='payments_received',
    )
    paid_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-paid_at']
        indexes = [
            models.Index(fields=['-paid_at'], name='payment_date_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=0),
                name='payment_amount_positive',
            ),
        ]

    @property
    def balance_after(self):
        return self.bill_total - self.previously_paid - self.amount

    def save(self, *args, **kwargs):
        if not self.receipt_number:
            self.receipt_number = f"RCT-{uuid.uuid4().hex[:10].upper()}"

        super().save(*args, **kwargs)

    def __str__(self):
        return self.receipt_number
