from django import forms

from .models import MedicinePrice, PrescriptionItem
from .services import MAX_QUANTITY, match_medicine


class PrescriptionItemForm(forms.ModelForm):

    class Meta:
        model = PrescriptionItem
        fields = [
            'medicine', 'dosage', 'instructions', 'quantity_prescribed',
        ]

        widgets = {
            'medicine': forms.TextInput(attrs={'class': 'form-control'}),
            'dosage': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'e.g. 500 mg tablet',
            }),
            'instructions': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'How, how often, how long',
            }),
            'quantity_prescribed': forms.NumberInput(attrs={
                'class': 'form-control',
                'min': 1,
                'max': MAX_QUANTITY,
            }),
        }

    def clean_quantity_prescribed(self):
        quantity = self.cleaned_data['quantity_prescribed']

        if quantity > MAX_QUANTITY:
            raise forms.ValidationError(
                f'Enter {MAX_QUANTITY:,} or fewer.'
            )

        return quantity


# Unused rows are ignored; the first must be filled in.
PrescriptionItemFormSet = forms.formset_factory(
    PrescriptionItemForm,
    min_num=1,
    validate_min=True,
    extra=4,
    max_num=5,
    validate_max=True,
)


class MedicinePriceForm(forms.ModelForm):

    class Meta:
        model = MedicinePrice
        fields = ['name', 'dosage', 'unit_price', 'is_active']

        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'dosage': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'e.g. 500 mg tablet',
            }),
            'unit_price': forms.NumberInput(attrs={
                'class': 'form-control',
                'step': '0.01',
                'min': '0.01',
            }),
            'is_active': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
            }),
        }


class DispenseForm(forms.Form):
    """Quantity and price-list entry for each outstanding medicine."""

    def __init__(self, *args, items, **kwargs):
        super().__init__(*args, **kwargs)
        self.items = [item for item in items if item.quantity_remaining]

        for item in self.items:
            self.fields[f'quantity_{item.pk}'] = forms.IntegerField(
                label=f'Quantity of {item} to give now',
                required=False,
                min_value=0,
                max_value=item.quantity_remaining,
                widget=forms.NumberInput(attrs={'class': 'form-control'}),
            )
            # What this page showed as already given.
            self.fields[f'seen_{item.pk}'] = forms.IntegerField(
                required=False,
                initial=item.quantity_dispensed,
                widget=forms.HiddenInput,
            )
            self.fields[f'medicine_{item.pk}'] = forms.ModelChoiceField(
                label=f'Price list entry for {item}',
                queryset=MedicinePrice.objects.filter(is_active=True),
                required=False,
                initial=match_medicine(item),
                empty_label='Not on the price list',
                widget=forms.Select(attrs={'class': 'form-select'}),
            )

        self.fields['note'] = forms.CharField(
            label='Note (optional)',
            required=False,
            max_length=300,
            widget=forms.TextInput(attrs={'class': 'form-control'}),
        )

    def rows(self):
        for item in self.items:
            yield (
                item,
                self[f'quantity_{item.pk}'],
                self[f'medicine_{item.pk}'],
            )

    def clean(self):
        cleaned_data = super().clean()

        if not self.errors and not any(self.get_quantities().values()):
            raise forms.ValidationError(
                'Enter the quantity given for at least one medicine.'
            )

        return cleaned_data

    def get_quantities(self):
        return {
            item.pk: self.cleaned_data.get(f'quantity_{item.pk}') or 0
            for item in self.items
        }

    def get_seen_dispensed(self):
        return {
            item.pk: self.cleaned_data.get(f'seen_{item.pk}')
            for item in self.items
        }

    def get_medicines(self):
        return {
            item.pk: self.cleaned_data.get(f'medicine_{item.pk}')
            for item in self.items
        }
