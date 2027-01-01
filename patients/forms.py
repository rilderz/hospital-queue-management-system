import re

from django import forms
from django.utils import timezone

from .models import Patient, Visit


OLDEST_AGE = 125


def clean_phone(value):
    """Accept usual ways of writing a phone number; refuse other text."""

    digits = re.sub(r'\D', '', value)

    if value and not (
        re.fullmatch(r'\+?[\d\s()./-]+', value) and 7 <= len(digits) <= 15
    ):
        raise forms.ValidationError(
            'Enter a phone number, for example 0712 345 678 or '
            '+254 712 345 678.'
        )

    return value


def clean_name(value):
    if value and not any(letter.isalpha() for letter in value):
        raise forms.ValidationError('Enter a name containing letters.')

    return value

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
            # The browser's date picker only accepts this format.
            'date_of_birth': forms.DateInput(
                attrs={'type': 'date'}, format='%Y-%m-%d',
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



    def clean_first_name(self):
        return clean_name(self.cleaned_data['first_name'])

    def clean_middle_name(self):
        return clean_name(self.cleaned_data['middle_name'])

    def clean_last_name(self):
        return clean_name(self.cleaned_data['last_name'])

    def clean_phone_number(self):
        return clean_phone(self.cleaned_data['phone_number'])

    def clean_emergency_contact_phone(self):
        return clean_phone(self.cleaned_data['emergency_contact_phone'])

    def clean_date_of_birth(self):
        born = self.cleaned_data['date_of_birth']
        today = timezone.localdate()

        if born > today:
            raise forms.ValidationError(
                'The date of birth cannot be in the future.'
            )

        if born.year < today.year - OLDEST_AGE:
            raise forms.ValidationError('Check the year of birth.')

        return born


class VisitRegistrationForm(forms.ModelForm):

    class Meta:
        model = Visit

        fields = [
            'reason_for_visit',
        ]

        widgets = {
            'reason_for_visit': forms.Textarea(
                attrs={
                    'class': 'form-control',
                    'rows': 4,
                    'placeholder': 'Describe the reason for the visit...',
                }
            ),
        }

        labels = {
            'reason_for_visit': 'Reason for Visit',
        }
