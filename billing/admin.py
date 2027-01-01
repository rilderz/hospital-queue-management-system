from django.contrib import admin

from audit.admin import RecordedPriceAdmin

from .models import Bill, BillItem, Payment, ServicePrice


@admin.register(ServicePrice)
class ServicePriceAdmin(RecordedPriceAdmin):
    list_display = ('code', 'name', 'category', 'unit_price', 'is_active')
    list_filter = ('category', 'is_active')
    search_fields = ('code', 'name')

    def has_delete_permission(self, request, obj=None):
        return False


class ReadOnlyAdmin(admin.ModelAdmin):
    """Bills change only through the billing services."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Bill)
class BillAdmin(ReadOnlyAdmin):
    list_display = (
        'bill_number', 'visit', 'total_charges', 'total_paid', 'status',
    )
    list_filter = ('status',)
    search_fields = (
        'bill_number',
        'visit__visit_number',
        'visit__patient__patient_number',
    )


@admin.register(BillItem)
class BillItemAdmin(ReadOnlyAdmin):
    list_display = (
        'bill', 'description', 'quantity', 'unit_price', 'amount',
        'added_by', 'added_at',
    )
    search_fields = ('bill__bill_number', 'description')


@admin.register(Payment)
class PaymentAdmin(ReadOnlyAdmin):
    list_display = (
        'receipt_number', 'bill', 'amount', 'method', 'received_by',
        'paid_at',
    )
    list_filter = ('method',)
    search_fields = ('receipt_number', 'bill__bill_number', 'reference')
