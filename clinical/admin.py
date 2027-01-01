from django.contrib import admin
from .models import TriageAssessment, Consultation

@admin.register(TriageAssessment)
class TriageAssessmentAdmin(admin.ModelAdmin):
    """Read-only: assessments are recorded from the triage page."""

    list_display =(
        'visit',
        'assessed_by',
        'priority',
        'assessed_at',
    )
    list_filter = (
        'priority',
        'assessed_at',
    )
    search_fields = (
        'visit__visit_number',
        'visit__patient__first_name',
        'visit__patient__last_name',
        'chief_complaint',
    )
    readonly_fields = (
        'assessed_at',
        'updated_at',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Consultation)
class ConsultationAdmin(admin.ModelAdmin):
    """Read-only: recorded by doctors from the consultation page."""

    list_display = (
        'visit',
        'doctor',
        'consulted_at',
        'updated_at',
    )


    search_fields = (
        'visit__visit_number',
        'visit__patient__first_name',
        'visit__patient__last_name',
        'diagnosis',
    )
    readonly_fields = (
        'consulted_at',
        'updated_at',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
