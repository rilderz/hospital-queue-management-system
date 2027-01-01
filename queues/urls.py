from django.urls import path
from . import views

app_name = 'queues'

urlpatterns = [
    path('', views.queue_dashboard, name='dashboard'),

    path('call-next/', views.call_next, name='call_next'),

    path(
        'start-service/<uuid:ticket_id>/',
        views.start_patient_service,
        name='start_service',
    ),

    path(
        'cancel/<uuid:ticket_id>/',
        views.cancel_patient_ticket,
        name='cancel_ticket',
    ),

    path(
        'complete-service/<uuid:ticket_id>/',
        views.complete_patient_service,
        name='complete_service',
    ),

    path(
        'priority/<uuid:ticket_id>/',
        views.change_priority,
        name='change_priority',
    ),

    path(
        'undo-priority/',
        views.undo_priority,
        name='undo_priority',
    ),
]
