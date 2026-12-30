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
]