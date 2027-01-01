from django.contrib import admin

from audit.admin import RecordedAdmin

from .models import (
    Department,
    QueueTicket,
    QueueEvent,
    QueueUndoAction,
)


@admin.register(Department)
class DepartmentAdmin(RecordedAdmin):
    list_display = ('name', 'code', 'is_active', 'created_at')
    search_fields = ('name', 'code')
    list_filter = ('is_active',)
    ordering = ('name',)

    # Patients are routed by code, so a code never changes once created.
    def get_readonly_fields(self, request, obj=None):
        return ('code',) if obj else ()

    # Deleting would unassign staff. Untick "Is active" instead.
    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(QueueTicket)
class QueueTicketAdmin(admin.ModelAdmin):
    """Read-only: the queue pages check permission and keep history."""

    list_display = (
        'ticket_number',
        'visit',
        'department',
        'priority',
        'status',
        'created_at',
    )
    search_fields = (
        'ticket_number',
        'visit__visit_number',
        'visit__patient__first_name',
        'visit__patient__last_name',
    )
    list_filter = ('department', 'priority', 'status')
    ordering = ('-created_at',)
    readonly_fields = (
        'ticket_number',
        'status',
        'created_at',
        'called_at',
        'started_at',
        'completed_at',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(QueueEvent)
class QueueEventAdmin(admin.ModelAdmin):
    list_display = (
        'ticket',
        'event_type',
        'performed_by',
        'created_at',
    )
    list_filter = ('event_type', 'created_at')
    search_fields = ('ticket__ticket_number', 'description')
    readonly_fields = (
        'ticket',
        'event_type',
        'performed_by',
        'previous_status',
        'new_status',
        'previous_priority',
        'new_priority',
        'description',
        'created_at',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(QueueUndoAction)
class QueueUndoActionAdmin(admin.ModelAdmin):
    list_display = (
        'department',
        'original_event',
        'created_by',
        'created_at',
        'undone_at',
        'undone_by',
    )
    readonly_fields = (
        'department',
        'original_event',
        'created_by',
        'created_at',
        'undone_at',
        'undone_by',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False