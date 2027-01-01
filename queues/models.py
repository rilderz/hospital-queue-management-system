
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class Department(models.Model):

    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def clean(self):
        super().clean()

        # A department being added has no tickets to look up yet.
        if self.pk and not self.is_active and self.tickets.filter(status__in=[
            QueueTicket.Status.WAITING,
            QueueTicket.Status.CALLED,
            QueueTicket.Status.IN_SERVICE,
        ]).exists():
            raise ValidationError(
                "This department still has patients in its queue, so it "
                "cannot be deactivated."
            )

    def __str__(self):
        return f"{self.code} - {self.name}"


class QueueTicket(models.Model):

    class Priority(models.IntegerChoices):
        ROUTINE = 0, 'Routine'
        PRIORITY = 1, 'Priority'
        URGENT = 2, 'Urgent'

    class Status(models.TextChoices):
        WAITING = 'WAITING', 'Waiting'
        CALLED = 'CALLED', 'Called'
        IN_SERVICE = 'IN_SERVICE', 'In Service'
        COMPLETED = 'COMPLETED', 'Completed'
        CANCELLED = 'CANCELLED', 'Cancelled'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    ticket_number = models.CharField(
        max_length=30,
        unique=True,
        editable=False,
    )

    visit = models.ForeignKey(
        'patients.Visit',
        on_delete=models.PROTECT,
        related_name='queue_tickets',
    )

    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name='tickets',
    )

    priority = models.PositiveSmallIntegerField(
        choices=Priority.choices,
        default=Priority.ROUTINE,
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.WAITING,
    )

    created_at = models.DateTimeField(auto_now_add=True)

    called_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    priority_set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='priority_assigned_tickets',
    )

    def save(self, *args, **kwargs):
        if not self.ticket_number:
            self.ticket_number = (
                f"TKT-{uuid.uuid4().hex[:10].upper()}"
            )

        super().save(*args, **kwargs)

    class Meta:
        ordering = ['-priority', 'created_at', 'id']
        indexes = [
            models.Index(
                fields=[
                    'department',
                    'status',
                    '-priority',
                    'created_at',
                ],
                name='queue_dispatch_idx',
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['visit'],
                condition=models.Q(
                    status__in=['WAITING', 'CALLED', 'IN_SERVICE'],
                ),
                name='one_active_ticket_per_visit',
            ),
        ]

    def __str__(self):
        return f"{self.ticket_number} - {self.department.name}"


class QueueEvent(models.Model):

    class EventType(models.TextChoices):
        CREATED = 'CREATED', 'Ticket Created'
        CALLED = 'CALLED', 'Patient Called'
        STARTED = 'STARTED', 'Service Started'
        COMPLETED = 'COMPLETED', 'Service Completed'
        CANCELLED = 'CANCELLED', 'Ticket Cancelled'
        PRIORITY_CHANGED = 'PRIORITY_CHANGED', 'Priority Changed'
        UNDO = 'UNDO', 'Administrative Undo'

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    ticket = models.ForeignKey(
        QueueTicket,
        on_delete=models.PROTECT,
        related_name='events',
    )

    event_type = models.CharField(
        max_length=30,
        choices=EventType.choices,
    )

    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='queue_events',
    )

    # A newly created ticket has no previous state.
    previous_status = models.CharField(
        max_length=20,
        null=True,
        blank=True,
    )

    new_status = models.CharField(
        max_length=20,
        null=True,
        blank=True,
    )

    previous_priority = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
    )

    new_priority = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
    )

    description = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Queue events cannot be modified.")

        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Queue events cannot be deleted.")

    def __str__(self):
        return f"{self.event_type} - {self.ticket.ticket_number}"


class QueueUndoAction(models.Model):
    """
    Persistent LIFO stack of reversible administrative actions.
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name='undo_actions',
    )

    original_event = models.OneToOneField(
        QueueEvent,
        on_delete=models.PROTECT,
        related_name='undo_action',
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_queue_undo_actions',
    )

    created_at = models.DateTimeField(auto_now_add=True)

    undone_at = models.DateTimeField(null=True, blank=True)

    undone_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='executed_queue_undo_actions',
    )

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f"Undo action for {self.original_event}"
