from django import forms

from accounts.models import User

from .models import EmergencyCase
from .services import CLINICAL_ROLES


def textarea(**attrs):
    return forms.Textarea(
        attrs={'class': 'form-control', 'rows': 3, **attrs}
    )


class EmergencyRegistrationForm(forms.Form):
    presenting_problem = forms.CharField(
        label='Presenting Problem',
        widget=textarea(),
    )


class AssignClinicianForm(forms.Form):
    clinician = forms.ModelChoiceField(
        label='Assigned Clinician',
        queryset=User.objects.filter(
            is_active=True,
            role__in=CLINICAL_ROLES,
        ).order_by('username'),
        widget=forms.Select(attrs={
            'class': 'form-select', 'aria-label': 'Assigned Clinician',
        }),
    )


class CaseNoteForm(forms.Form):
    note = forms.CharField(
        label='Clinical Note',
        widget=textarea(**{'aria-label': 'Clinical Note'}),
    )


class CloseCaseForm(forms.Form):
    outcome = forms.ChoiceField(
        choices=[('', 'Select an outcome')] + EmergencyCase.Outcome.choices,
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    summary = forms.CharField(label='Closing Summary', widget=textarea())
