from django.conf import settings
from django.db import models

from queues.models import QueueTicket


class TriageAssessment(models.Model):
    """Nursing assessment and urgency recorded for an outpatient visit."""

    visit = models.OneToOneField(
        'patients.Visit',
        on_delete=models.PROTECT,
        related_name='clinical_assessment',
    )

    assessed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='triage_assessments',
    )

    chief_complaint = models.CharField(max_length=500)
    symptoms = models.TextField(blank=True)

    temperature_c = models.DecimalField(
        max_digits=4,
        decimal_places=1,
        null=True,
        blank=True,
    )

    systolic_bp = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
    )

    diastolic_bp = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
    )

    pulse_bpm = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
    )

    respiratory_rate = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
    )

    oxygen_saturation = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
    )

    weight_kg = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
    )

    priority = models.PositiveSmallIntegerField(
        choices=QueueTicket.Priority.choices,
        default=QueueTicket.Priority.ROUTINE,
    )

    priority_justification = models.TextField(blank=True)

    clinical_notes = models.TextField(blank=True)

    # Explicit triage completion tracking.
    is_completed = models.BooleanField(default=False)

    completed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    assessed_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']
        verbose_name = 'triage assessment'
        verbose_name_plural = 'triage assessments'

    def __str__(self):
        return f'Triage for {self.visit.visit_number}'


class Consultation(models.Model):
    """Doctor's assessment, diagnosis and plan for an outpatient visit."""

    visit = models.OneToOneField(
        'patients.Visit',
        on_delete=models.PROTECT,
        related_name='consultation',
    )

    doctor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='clinical_consultations',
    )

    history = models.TextField(blank=True)
    examination = models.TextField(blank=True)
    diagnosis = models.TextField()
    treatment_plan = models.TextField(blank=True)
    follow_up = models.TextField(blank=True)

    consulted_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']

    def __str__(self):
        return f'Consultation for {self.visit.visit_number}'
