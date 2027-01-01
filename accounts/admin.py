
from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin

from audit.admin import RecordedAdmin

from .forms import AdminLoginForm
from .models import User


admin.site.login_form = AdminLoginForm


@admin.register(User)
class CustomUserAdmin(RecordedAdmin, UserAdmin):
    list_display = (
        'username',
        'email',
        'first_name',
        'last_name',
        'role',
        'department',
        'assigned_department',
        'is_staff',
        'is_active',
    )

    list_filter = (
        'role',
        'department',
        'assigned_department',
        'is_staff',
        'is_active',
    )

    search_fields = (
        'username',
        'first_name',
        'last_name',
        'email',
    )

    fieldsets = UserAdmin.fieldsets + (
        ('Hospital Information', {
            'fields': (
                'role',
                'phone_number',
                'department',
                'assigned_department',
            ),
        }),
    )

    add_fieldsets = UserAdmin.add_fieldsets + (
        ('Hospital Information', {
            'fields': (
                'role',
                'phone_number',
                'department',
                'assigned_department',
            ),
        }),
    )

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)

        if (
            obj.role in User.DEPARTMENT_ROLES
            and obj.assigned_department is None
        ):
            messages.warning(
                request,
                f"{obj.username} has no assigned department, so cannot "
                f"work in any queue.",
            )

    # Deleting an account would erase its name from clinical and queue
    # history. Untick "Active" instead.
    def has_delete_permission(self, request, obj=None):
        return False
