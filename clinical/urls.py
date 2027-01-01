from django.urls import path
from . import views

app_name = 'clinical'
urlpatterns = [
    path(
        'triage/',
        views.triage_dashboard,
        name='triage_dashboard',
    ),
    path(
        'triage/assess/<uuid:ticket_id>/',
        views.triage_assessment,
        name='triage_assessment',
    ),
    path(
        'consultations/',
        views.consultation_dashboard,
        name='consultation_dashboard',
    ),
    path(
        'consultations/call-next/',
        views.consultation_call_next,
        name='consultation_call_next',
    ),
    path(
        'consultations/<uuid:ticket_id>/start/',
        views.consultation_start,
        name='consultation_start',
    ),
    path(
        'consultations/<uuid:ticket_id>/',
        views.consultation,
        name='consultation',
    ),
]
