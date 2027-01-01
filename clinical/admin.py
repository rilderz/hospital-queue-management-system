from django.contrib import admin
from .models import TriageAssessment, Consultation

@admin.register(TriageAssessment)
class TriageAssessmentAdmin(admin.ModelAdmin):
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

@admin.register(Consultation)
class ConsultationAdmin(admin.ModelAdmin):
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