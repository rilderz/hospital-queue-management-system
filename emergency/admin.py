from django.contrib import admin

from .models import EmergencyCase, EmergencyCaseEvent


class ReadOnlyAdmin(admin.ModelAdmin):
    """Cases change only through the emergency services."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(EmergencyCase)
class EmergencyCaseAdmin(ReadOnlyAdmin):
    list_display = (
        'case_number', 'visit', 'status', 'assigned_clinician', 'created_at',
    )
    list_filter = ('status', 'outcome')
    search_fields = (
        'case_number',
        'visit__visit_number',
        'visit__patient__first_name',
        'visit__patient__last_name',
    )


@admin.register(EmergencyCaseEvent)
class EmergencyCaseEventAdmin(ReadOnlyAdmin):
    list_display = ('case', 'event_type', 'performed_by', 'created_at')
    list_filter = ('event_type',)
