import uuid

from django.conf import settings
from django.db import models

from queues.cancellation import CancellationDetails


class LabRequest(CancellationDetails):
    """One laboratory investigation requested by a doctor for a visit."""

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        IN_PROGRESS = 'IN_PROGRESS', 'In Progress'
        COMPLETED = 'COMPLETED', 'Completed'
        CANCELLED = 'CANCELLED', 'Cancelled'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    request_number = models.CharField(
        max_length=20,
        unique=True,
        editable=False,
    )

    visit = models.ForeignKey(
        'patients.Visit',
        on_delete=models.PROTECT,
        related_name='lab_requests',
    )

    test_name = models.CharField('investigation', max_length=200)
    clinical_reason = models.TextField(blank=True)

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='lab_requests_made',
    )
    requested_at = models.DateTimeField(auto_now_add=True)

    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lab_requests_started',
    )
    started_at = models.DateTimeField(null=True, blank=True)

    result = models.TextField(blank=True)
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lab_requests_completed',
    )
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['requested_at']

    def save(self, *args, **kwargs):
        if not self.request_number:
            self.request_number = f"LAB-{uuid.uuid4().hex[:10].upper()}"

        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.request_number} - {self.test_name}"
