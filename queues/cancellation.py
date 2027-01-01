"""Rules shared by everything in the hospital that can be cancelled."""

from django.conf import settings
from django.db import models
from django.utils import timezone


REASON_MAX_LENGTH = 300


def require_confirmation(data, what='cancellation'):
    """Refuse a submitted form whose confirmation was not accepted."""

    if data.get('confirmed') != 'yes':
        raise ValueError(f"Confirm the {what} before continuing.")


def clean_reason(reason, what, action='cancel'):
    """Return the reason without surrounding spaces, or refuse."""

    if not isinstance(reason, str) or not reason.strip():
        raise ValueError(f"A reason is required to {action} this {what}.")

    reason = reason.strip()

    if len(reason) > REASON_MAX_LENGTH:
        raise ValueError(
            f"The reason must be {REASON_MAX_LENGTH} characters or fewer."
        )

    return reason


def require_cancellable(record, what, allowed_statuses):
    """Refuse a locked record that is cancelled or past cancelling."""

    if record.status == record.Status.CANCELLED:
        raise ValueError(f"This {what} has already been cancelled.")

    if record.status not in allowed_statuses:
        raise ValueError(
            f"This {what} cannot be cancelled because it is "
            f"{record.get_status_display().lower()}."
        )


class CancellationDetails(models.Model):
    """Who cancelled a record, when and why."""

    cancellation_reason = models.CharField(
        max_length=REASON_MAX_LENGTH, blank=True,
    )
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='%(class)ss_cancelled',
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        abstract = True

    def mark_cancelled(self, reason, actor):
        self.status = self.Status.CANCELLED
        self.cancellation_reason = reason
        self.cancelled_by = actor
        self.cancelled_at = timezone.now()
        self.save(update_fields=[
            'status', 'cancellation_reason', 'cancelled_by', 'cancelled_at',
        ])
