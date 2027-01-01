from django.contrib import admin

from .activity import Action, describe_changes, record
from .models import ActivityLog


class RecordedAdmin(admin.ModelAdmin):
    """Copies changes made in Django admin to the audit trail."""

    added_action = Action.ADMINISTRATION
    changed_action = Action.ADMINISTRATION

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        request.recorded_changes = describe_changes(form, not change)

    def record_change(self, request, obj, action):
        lines = getattr(request, 'recorded_changes', None)

        # Setting a password is the one change that skips save_model.
        record(
            action,
            request.user,
            request,
            subject=f'{obj._meta.verbose_name}: {obj}',
            summary=(
                'Password set by an administrator' if lines is None
                else '\n'.join(lines) or 'Saved without changes'
            ),
        )

    def log_addition(self, request, obj, message):
        self.record_change(request, obj, self.added_action)
        return super().log_addition(request, obj, message)

    def log_change(self, request, obj, message):
        self.record_change(request, obj, self.changed_action)
        return super().log_change(request, obj, message)


class RecordedPriceAdmin(RecordedAdmin):
    added_action = Action.PRICE_ADDED
    changed_action = Action.PRICE_CHANGED


@admin.register(ActivityLog)
class ActivityLogAdmin(admin.ModelAdmin):
    """Read-only. Staff use the audit trail page."""

    list_display = ('created_at', 'action', 'actor', 'subject')
    list_filter = ('action',)
    search_fields = ('subject', 'actor__username')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
