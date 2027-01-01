
import uuid

from django.db import models


class Patient(models.Model):

    class Gender(models.TextChoices):
        MALE = 'M', 'Male'
        FEMALE = 'F', 'Female'
        OTHER = 'O', 'Other'
        UNDISCLOSED = 'U', 'Undisclosed'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    patient_number = models.CharField(
        max_length=20,
        unique=True,
        editable=False,
    )

    first_name = models.CharField(max_length=100)
    middle_name = models.CharField(max_length=100, blank=True)
    last_name = models.CharField(max_length=100)

    date_of_birth = models.DateField()

    gender = models.CharField(
        max_length=1,
        choices=Gender.choices,
    )

    phone_number = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)

    address = models.TextField(blank=True)

    emergency_contact_name = models.CharField(
        max_length=200,
        blank=True,
    )

    emergency_contact_phone = models.CharField(
        max_length=20,
        blank=True,
    )

    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        if not self.patient_number:
            from django.utils import timezone

            year = timezone.now().year
            self.patient_number = (
                f"PAT-{year}-{uuid.uuid4().hex[:8].upper()}"
            )

        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.patient_number} - {self.first_name} {self.last_name}"

class Visit(models.Model):

    class Status(models.TextChoices):
        OPEN = 'OPEN', 'Open'
        IN_PROGRESS = 'IN_PROGRESS', 'In Progress'
        COMPLETED = 'COMPLETED', 'Completed'
        CANCELLED = 'CANCELLED', 'Cancelled'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    visit_number = models.CharField(
        max_length=20,
        unique=True,
        editable=False,
    )
    patient = models.ForeignKey(
        Patient,
        on_delete=models.PROTECT,
        related_name='visits',
    )

    visit_date = models.DateTimeField(auto_now_add=True)

    reason_for_visit = models.TextField(max_length=500, blank=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.OPEN,
    )
    registered_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='registered_visits',
    )

    completed_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        if not self.visit_number:
            from django.utils import timezone

            year = timezone.now().year
            self.visit_number = (
                f"VIS-{year}-{uuid.uuid4().hex[:8].upper()}"
            )

        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.visit_number} - {self.patient}"


class VisitClosure(models.Model):
    """Append-only record of an administrator closing a visit."""

    visit = models.OneToOneField(
        Visit,
        on_delete=models.PROTECT,
        related_name='closure',
    )

    # The record must always name who closed the visit.
    closed_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.PROTECT,
        related_name='visit_closures',
    )

    reason = models.CharField(max_length=300)
    previous_status = models.CharField(
        max_length=20, choices=Visit.Status.choices,
    )
    new_status = models.CharField(
        max_length=20, choices=Visit.Status.choices,
    )
    closed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-closed_at', '-id']

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Visit closures cannot be modified.")

        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Visit closures cannot be deleted.")

    def __str__(self):
        return f"Closure of {self.visit.visit_number}"
