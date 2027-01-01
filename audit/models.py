from django.conf import settings
from django.db import models


class ActivityLog(models.Model):
    """
    Append-only record of actions that have no history of their own.

    Queue tickets, emergency cases and visit closures keep their own
    events. The audit trail page shows all of them.
    """

    class Action(models.TextChoices):
        SIGNED_IN = 'SIGNED_IN', 'Signed in'
        SIGNED_OUT = 'SIGNED_OUT', 'Signed out'
        SIGN_IN_FAILED = 'SIGN_IN_FAILED', 'Failed sign-in'
        SIGN_IN_LOCKED = 'SIGN_IN_LOCKED', 'Sign-in locked'
        PASSWORD_CHANGED = 'PASSWORD_CHANGED', 'Password changed'
        PATIENT_REGISTERED = 'PATIENT_REGISTERED', 'Patient registered'
        PATIENT_UPDATED = 'PATIENT_UPDATED', 'Patient details changed'
        PRICE_ADDED = 'PRICE_ADDED', 'Price added'
        PRICE_CHANGED = 'PRICE_CHANGED', 'Price changed'
        ADMINISTRATION = 'ADMINISTRATION', 'Administration'

    action = models.CharField(max_length=30, choices=Action.choices)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='activity',
    )
    # What was acted on, such as a patient number or a service.
    subject = models.CharField(max_length=200, blank=True)
    patient = models.ForeignKey(
        'patients.Patient',
        on_delete=models.PROTECT,
        null=True,
        related_name='activity',
    )
    summary = models.TextField(blank=True)
    # Personal details, left out of what auditors see.
    private_detail = models.TextField(blank=True)
    address = models.GenericIPAddressField(null=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("The activity log cannot be modified.")

        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("The activity log cannot be deleted.")

    def __str__(self):
        return f"{self.get_action_display()} {self.subject}".strip()


class FormSubmission(models.Model):
    """
    A form that has been accepted, identified by the key printed in it.

    The key is unique, so PostgreSQL lets only one copy of a form through
    even when a double click sends two at the same moment.
    """

    key = models.UUIDField(primary_key=True, editable=False)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='+',
    )
    submitted_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return str(self.key)
