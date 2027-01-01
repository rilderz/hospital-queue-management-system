from django import forms

from .models import Consultation, TriageAssessment


# Physically possible limits. They catch typing mistakes only and say
# nothing about whether a reading is clinically normal.
VITAL_SIGN_LIMITS = {
    'temperature_c': (20, 46),
    'systolic_bp': (0, 350),
    'diastolic_bp': (0, 250),
    'pulse_bpm': (0, 350),
    'respiratory_rate': (0, 120),
    'oxygen_saturation': (0, 100),
    'weight_kg': (0.2, 650),
}


class TriageAssessmentForm(forms.ModelForm):

    priority_justification = forms.CharField(
        required=True,
        label='Clinical justification for assigned priority',
        widget=forms.Textarea(attrs={
            'rows': 3,
            'placeholder': (
                'Explain the clinical findings supporting '
                'the assigned priority.'
            ),
            'class': 'form-control',
        }),
    )

    class Meta:
        model = TriageAssessment

        fields = [
            'chief_complaint',
            'symptoms',
            'temperature_c',
            'systolic_bp',
            'diastolic_bp',
            'pulse_bpm',
            'respiratory_rate',
            'oxygen_saturation',
            'weight_kg',
            'priority',
            'priority_justification',
            'clinical_notes',
        ]

        widgets = {
            'chief_complaint': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Main reason for the visit',
            }),

            'symptoms': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
            }),

            'clinical_notes': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
            }),

            'temperature_c': forms.NumberInput(attrs={
                'class': 'form-control',
                'step': '0.1',
            }),

            'systolic_bp': forms.NumberInput(attrs={
                'class': 'form-control',
            }),

            'diastolic_bp': forms.NumberInput(attrs={
                'class': 'form-control',
            }),

            'pulse_bpm': forms.NumberInput(attrs={
                'class': 'form-control',
            }),

            'respiratory_rate': forms.NumberInput(attrs={
                'class': 'form-control',
            }),

            'oxygen_saturation': forms.NumberInput(attrs={
                'class': 'form-control',
                'step': '0.01',
            }),

            'weight_kg': forms.NumberInput(attrs={
                'class': 'form-control',
                'step': '0.1',
            }),

            'priority': forms.Select(attrs={
                'class': 'form-select',
            }),
        }

    def clean(self):
        cleaned_data = super().clean()

        for name, (low, high) in VITAL_SIGN_LIMITS.items():
            value = cleaned_data.get(name)

            if value is not None and not low <= value <= high:
                self.add_error(
                    name, f'Enter a value between {low} and {high}.'
                )

        systolic = cleaned_data.get('systolic_bp')
        diastolic = cleaned_data.get('diastolic_bp')

        if systolic is not None and diastolic is not None:
            if systolic <= diastolic:
                self.add_error(
                    'diastolic_bp',
                    'Diastolic blood pressure must be lower '
                    'than systolic blood pressure.',
                )

        return cleaned_data


class ConsultationForm(forms.ModelForm):
    """
    Doctor's consultation notes.

    Notes can be saved while the consultation is under way. A diagnosis
    is only mandatory when the doctor completes the visit.
    """

    def __init__(self, *args, completing=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['diagnosis'].required = completing

    class Meta:
        model = Consultation

        fields = [
            'history',
            'examination',
            'diagnosis',
            'treatment_plan',
            'follow_up',
        ]

        labels = {
            'history': 'Patient History',
            'examination': 'Examination Findings',
            'diagnosis': 'Diagnosis (required to complete the visit)',
            'treatment_plan': 'Treatment Plan',
            'follow_up': 'Follow-up Instructions',
        }

        widgets = {
            name: forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
            })
            for name in fields
        }
