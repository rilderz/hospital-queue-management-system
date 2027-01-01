
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .forms import AdminLoginForm
from .models import User


admin.site.login_form = AdminLoginForm


@admin.register(User)
class CustomUserAdmin(UserAdmin):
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

    # Deleting an account would erase its name from clinical and queue
    # history. Untick "Active" instead.
    def has_delete_permission(self, request, obj=None):
        return False
