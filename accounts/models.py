
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models

from .managers import StaffManager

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

    # Roles that do nothing outside a department. Nurses and doctors may
    # still work on emergency cases.
    DEPARTMENT_ROLES = [
        Role.NURSE, Role.DOCTOR, Role.RECEPTIONIST, Role.QUEUE_MANAGER,
    ]

    objects = StaffManager()

    def clean(self):
        super().clean()

        department = self.assigned_department

        if department is None:
            return

        only_in = {'LABORATORY': 'LAB', 'PHARMACIST': 'PHARM'}
        required = only_in.get(self.role)
        is_mismatch = (
            department.code != required if required
            else self.role in ('NURSE', 'DOCTOR')
            and department.code in only_in.values()
        )

        if is_mismatch:
            raise ValidationError(
                f"{self.get_role_display()} cannot be assigned to "
                f"{department.name}."
            )

    def __str__(self):
        return f"{self.username} ({self.get_role_display()})"