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
        '<uuid:pk>/',
        views.patient_detail,
        name='patient_detail',
    ),
]