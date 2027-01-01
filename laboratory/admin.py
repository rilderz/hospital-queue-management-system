from django.contrib import admin

from .models import LabRequest


@admin.register(LabRequest)
class LabRequestAdmin(admin.ModelAdmin):
    """Read-only: requests change only through the laboratory services."""

    list_display = (
        'request_number', 'test_name', 'visit', 'status', 'requested_at',
    )
    list_filter = ('status',)
    search_fields = (
        'request_number',
        'test_name',
        'visit__visit_number',
        'visit__patient__first_name',
        'visit__patient__last_name',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
