from django import forms

from .models import LabRequest


class LabRequestForm(forms.ModelForm):

    class Meta:
        model = LabRequest
        fields = ['test_name', 'clinical_reason']

        labels = {
            'test_name': 'Investigation',
            'clinical_reason': 'Clinical Reason',
        }

        widgets = {
            'test_name': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'For example, full blood count',
            }),
            'clinical_reason': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
            }),
        }


class LabResultForm(forms.Form):
    result = forms.CharField(
        label='Result',
        widget=forms.Textarea(attrs={
            'class': 'form-control',
            'rows': 6,
        }),
    )
