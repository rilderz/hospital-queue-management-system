from django.contrib import admin

from audit.admin import RecordedPriceAdmin

from .models import (
    DispensingRecord,
    MedicinePrice,
    Prescription,
    PrescriptionItem,
)


class ReadOnlyMixin:
    """Prescriptions change only through the pharmacy services."""

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class PrescriptionItemInline(ReadOnlyMixin, admin.TabularInline):
    model = PrescriptionItem
    extra = 0


@admin.register(Prescription)
class PrescriptionAdmin(ReadOnlyMixin, admin.ModelAdmin):
    inlines = [PrescriptionItemInline]
    list_display = (
        'prescription_number', 'visit', 'status', 'prescribed_at',
    )
    list_filter = ('status',)
    search_fields = (
        'prescription_number',
        'visit__visit_number',
        'visit__patient__first_name',
        'visit__patient__last_name',
    )


@admin.register(DispensingRecord)
class DispensingRecordAdmin(ReadOnlyMixin, admin.ModelAdmin):
    list_display = ('item', 'quantity', 'dispensed_by', 'dispensed_at')


@admin.register(MedicinePrice)
class MedicinePriceAdmin(RecordedPriceAdmin):
    list_display = ('name', 'dosage', 'unit_price', 'is_active')
    list_filter = ('is_active',)
    search_fields = ('name', 'dosage')

    def has_delete_permission(self, request, obj=None):
        return False
