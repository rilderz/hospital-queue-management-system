import uuid

from django.conf import settings
from django.db import models


class EmergencyCaseQuerySet(models.QuerySet):

    def open(self):
        return self.exclude(status=EmergencyCase.Status.CLOSED)


class EmergencyCase(models.Model):
    """An emergency visit, handled outside the ordinary queues."""

    class Status(models.TextChoices):
        WAITING = 'WAITING', 'Awaiting Clinician'
        IN_TREATMENT = 'IN_TREATMENT', 'In Treatment'
        OBSERVATION = 'OBSERVATION', 'Under Observation'
        CLOSED = 'CLOSED', 'Closed'

    class Outcome(models.TextChoices):
        DISCHARGED = 'DISCHARGED', 'Discharged'
        ADMITTED = 'ADMITTED', 'Admitted'
        REFERRED = 'REFERRED', 'Referred to another facility'
        LEFT = 'LEFT', 'Left before completion'
        DECEASED = 'DECEASED', 'Deceased'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    case_number = models.CharField(
        max_length=20,
        unique=True,
        editable=False,
    )

    # The patient is always reached through the visit, so the two
    # can never disagree.
    visit = models.OneToOneField(
        'patients.Visit',
        on_delete=models.PROTECT,
        related_name='emergency_case',
    )

    presenting_problem = models.TextField()

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.WAITING,
    )

    registered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='registered_emergency_cases',
    )

    assigned_clinician = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_emergency_cases',
    )

    created_at = models.DateTimeField(auto_now_add=True)
    treatment_started_at = models.DateTimeField(null=True, blank=True)

    outcome = models.CharField(
        max_length=20,
        choices=Outcome.choices,
        blank=True,
    )
    closing_summary = models.TextField(blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='closed_emergency_cases',
    )

    objects = EmergencyCaseQuerySet.as_manager()

    class Meta:
        ordering = ['created_at']

    @property
    def patient(self):
        return self.visit.patient

    def save(self, *args, **kwargs):
        if not self.case_number:
            self.case_number = f"EMG-{uuid.uuid4().hex[:10].upper()}"

        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.case_number} ({self.get_status_display()})"


class EmergencyCaseEvent(models.Model):
    """Append-only history of an emergency case, including its notes."""

    class EventType(models.TextChoices):
        REGISTERED = 'REGISTERED', 'Case Registered'
        ASSIGNED = 'ASSIGNED', 'Clinician Assigned'
        STATUS_CHANGED = 'STATUS_CHANGED', 'Status Changed'
        NOTE = 'NOTE', 'Clinical Note'
        CLOSED = 'CLOSED', 'Case Closed'

    case = models.ForeignKey(
        EmergencyCase,
        on_delete=models.PROTECT,
        related_name='events',
    )

    event_type = models.CharField(
        max_length=20,
        choices=EventType.choices,
    )

    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='emergency_case_events',
    )

    description = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Emergency case events cannot be modified.")

        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Emergency case events cannot be deleted.")

    def __str__(self):
        return f"{self.event_type} - {self.case.case_number}"
