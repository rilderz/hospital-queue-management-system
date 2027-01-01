from datetime import timedelta

from django import forms
from django.utils import timezone


class PeriodForm(forms.Form):
    """The dates a report covers, as local calendar days."""

    PERIODS = [
        ('today', 'Today'),
        ('7days', 'Last 7 days'),
        ('30days', 'Last 30 days'),
        ('month', 'This month'),
        ('custom', 'Custom dates'),
    ]

    period = forms.ChoiceField(
        choices=PERIODS,
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    start = forms.DateField(
        label='From',
        required=False,
        widget=forms.DateInput(
            attrs={'class': 'form-control', 'type': 'date'},
            format='%Y-%m-%d',
        ),
    )
    end = forms.DateField(
        label='To',
        required=False,
        widget=forms.DateInput(
            attrs={'class': 'form-control', 'type': 'date'},
            format='%Y-%m-%d',
        ),
    )

    def clean(self):
        data = super().clean()

        if data.get('period') == 'custom' and not self.errors:
            if not data['start'] or not data['end']:
                raise forms.ValidationError(
                    'Enter both dates for a custom period.'
                )

            if data['start'] > data['end']:
                raise forms.ValidationError(
                    'The first date must not be after the last date.'
                )

        return data

    def get_dates(self):
        """Return the first and last day, both included."""

        today = timezone.localdate()
        period = self.cleaned_data['period']

        if period == 'custom':
            return self.cleaned_data['start'], self.cleaned_data['end']

        return {
            'today': today,
            '7days': today - timedelta(days=6),
            '30days': today - timedelta(days=29),
            'month': today.replace(day=1),
        }[period], today
