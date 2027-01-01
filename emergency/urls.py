from django.urls import path

from . import views

app_name = 'emergency'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('register/<uuid:patient_pk>/', views.register, name='register'),
    path('<uuid:case_id>/', views.detail, name='detail'),
    path('<uuid:case_id>/assign/', views.assign, name='assign'),
    path('<uuid:case_id>/status/', views.change_status, name='change_status'),
    path('<uuid:case_id>/notes/', views.add_note, name='add_note'),
    path('<uuid:case_id>/close/', views.close, name='close'),
]
