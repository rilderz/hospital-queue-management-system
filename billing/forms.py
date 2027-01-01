import uuid
from decimal import Decimal

from django import forms

from pharmacy.models import MedicinePrice

from .models import Payment, ServicePrice


def control(widget, **attrs):
    return widget(attrs={'class': 'form-control', **attrs})


class ServicePriceForm(forms.ModelForm):

    class Meta:
        model = ServicePrice
        fields = [
            'code', 'name', 'category', 'description', 'unit_price',
            'is_active',
        ]

        widgets = {
            'code': control(forms.TextInput, placeholder='e.g. CONS-01'),
            'name': control(forms.TextInput),
            'category': forms.Select(attrs={'class': 'form-select'}),
            'description': control(forms.Textarea, rows=3),
            'unit_price': control(
                forms.NumberInput, step='0.01', min='0.01',
            ),
            'is_active': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
            }),
        }


class ChargeForm(forms.Form):
    """Choose a service. Laboratory tests are charged individually."""

    service = forms.ModelChoiceField(
        queryset=ServicePrice.objects.none(),
        empty_label='Select a service',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    quantity = forms.IntegerField(
        min_value=1,
        max_value=1000,
        initial=1,
        widget=control(forms.NumberInput),
    )
    submission_key = forms.UUIDField(
        initial=uuid.uuid4, widget=forms.HiddenInput,
    )

    # Only sent from the review step, with the price the cashier saw.
    expected_price = forms.DecimalField(
        required=False, widget=forms.HiddenInput,
    )

    def __init__(self, *args, lab_request=None, **kwargs):
        super().__init__(*args, **kwargs)
        services = ServicePrice.objects.filter(is_active=True)
        laboratory = ServicePrice.Category.LABORATORY

        if lab_request is None:
            services = services.exclude(category=laboratory)
        else:
            services = services.filter(category=laboratory)
            self.fields['service'].initial = services.filter(
                name__iexact=lab_request.test_name
            ).first()
            self.fields['quantity'].widget = forms.HiddenInput()

        self.fields['service'].queryset = services


class MedicineChargeForm(forms.Form):
    medicine = forms.ModelChoiceField(
        queryset=MedicinePrice.objects.filter(is_active=True),
        empty_label='Select the matching medicine',
        widget=forms.Select(attrs={'class': 'form-select'}),
    )


class PaymentForm(forms.Form):
    amount = forms.DecimalField(
        label='Amount received (KES)',
        max_digits=14,
        decimal_places=2,
        min_value=Decimal('0.01'),
        widget=control(forms.NumberInput, step='0.01'),
    )
    method = forms.ChoiceField(
        label='Payment method',
        choices=[('', 'Select a method')] + Payment.Method.choices,
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    reference = forms.CharField(
        label='Transaction reference (required unless cash)',
        max_length=100,
        required=False,
        widget=control(forms.TextInput),
    )
    notes = forms.CharField(
        max_length=300,
        required=False,
        widget=control(forms.TextInput),
    )
    submission_key = forms.UUIDField(
        initial=uuid.uuid4, widget=forms.HiddenInput,
    )
