
from django.contrib.auth.models import AbstractUser
from django.db import models

class User(AbstractUser):

    class Role(models.TextChoices):
        ADMIN = 'ADMIN', 'System Administrator'
        RECEPTIONIST = 'RECEPTIONIST', 'Receptionist'
        NURSE = 'NURSE', 'Triage Nurse'
        DOCTOR = 'DOCTOR', 'Doctor'
        LABORATORY = 'LABORATORY', 'Laboratory Staff'
        PHARMACIST = 'PHARMACIST', 'Pharmacist'
        CASHIER = 'CASHIER', 'Cashier'
        QUEUE_MANAGER = 'QUEUE_MANAGER', 'Queue Manager'
        AUDITOR = 'AUDITOR', 'Auditor'

    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.RECEPTIONIST,
    )

    phone_number = models.CharField(
        max_length=20,
        blank=True,
    )

    # Existing text field retained temporarily for data migration.
    department = models.CharField(
        max_length=100,
        blank=True,
    )

    # Proper relationship to the hospital department.
    assigned_department = models.ForeignKey(
        'queues.Department',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='staff_members',
    )

    def __str__(self):
        return f"{self.username} ({self.get_role_display()})"