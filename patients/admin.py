from django.contrib import admin

from .models import VisitClosure


@admin.register(VisitClosure)
class VisitClosureAdmin(admin.ModelAdmin):
    """Read-only: visits are closed from the visit page."""

    list_display = ('visit', 'closed_by', 'new_status', 'closed_at')
    search_fields = ('visit__visit_number', 'reason')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
