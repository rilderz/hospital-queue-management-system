from django.urls import path

from . import views

app_name = 'pharmacy'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path(
        'visits/<uuid:visit_id>/prescribe/',
        views.prescribe,
        name='prescribe',
    ),
    path('prices/', views.price_list, name='price_list'),
    path('prices/add/', views.price_edit, name='price_add'),
    path(
        'prices/<uuid:medicine_id>/edit/',
        views.price_edit,
        name='price_edit',
    ),
    path('<uuid:prescription_id>/', views.detail, name='detail'),
    path('<uuid:prescription_id>/cancel/', views.cancel, name='cancel'),
]
