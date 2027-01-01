from django.urls import path

from . import views

urlpatterns = [
    path('', views.patient_list, name='patient_list'),

    path('register/', views.register_patient, name='patient_register'),

    path(
        '<uuid:patient_pk>/visits/register/',
        views.register_visit,
        name='visit_register',
    ),

    path(
        '<uuid:patient_pk>/visits/<uuid:visit_pk>/',
        views.visit_detail,
        name='visit_detail',
    ),

    path(
        '<uuid:patient_pk>/visits/<uuid:visit_pk>/close/',
        views.visit_close,
        name='visit_close',
    ),

    path(
        '<uuid:pk>/history/',
        views.patient_history,
        name='patient_history',
    ),

    path('<uuid:pk>/edit/', views.edit_patient, name='patient_edit'),

    path(
        '<uuid:pk>/',
        views.patient_detail,
        name='patient_detail',
    ),
]