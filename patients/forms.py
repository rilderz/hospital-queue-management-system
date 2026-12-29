
from django import forms

from .models import Patient, Visit
from queues.models import Department


class PatientRegistrationForm(forms.ModelForm):

    class Meta:
        model = Patient

        fields = [
            'first_name',
            'middle_name',
            'last_name',
            'date_of_birth',
            'gender',
            'phone_number',
            'email',
            'address',
            'emergency_contact_name',
            'emergency_contact_phone',
        ]

        widgets = {
            'date_of_birth': forms.DateInput(
                attrs={'type': 'date'}
            ),
            'address': forms.Textarea(
                attrs={'rows': 3}
            ),
        }

        labels = {
            'first_name': 'First Name',
            'middle_name': 'Middle Name',
            'last_name': 'Last Name',
            'date_of_birth': 'Date of Birth',
            'gender': 'Gender',
            'phone_number': 'Phone Number',
            'email': 'Email Address',
            'address': 'Residential Address',
            'emergency_contact_name': 'Emergency Contact Name',
            'emergency_contact_phone': 'Emergency Contact Phone',
        }


class VisitRegistrationForm(forms.ModelForm):

    department = forms.ModelChoiceField(
        queryset=Department.objects.none(),
        empty_label='Select Department',
        label='Department',
    )

    class Meta:
        model = Visit

        fields = [
            'reason_for_visit',
        ]

        widgets = {
            'reason_for_visit': forms.Textarea(
                attrs={
                    'rows': 4,
                    'placeholder': 'Describe the reason for the visit...',
                }
            ),
        }

        labels = {
            'reason_for_visit': 'Reason for Visit',
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)

        active_departments = Department.objects.filter(
            is_active=True
        )

        if user and user.is_authenticated:
            if user.role == 'ADMIN':
                self.fields['department'].queryset = active_departments

            elif user.role == 'RECEPTIONIST':
                if user.assigned_department_id:
                    self.fields['department'].queryset = (
                        active_departments.filter(
                            pk=user.assigned_department_id
                        )
                    )
