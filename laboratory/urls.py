from django.urls import path

from . import views

app_name = 'laboratory'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('my-requests/', views.my_requests, name='my_requests'),
    path(
        'visits/<uuid:visit_id>/request/',
        views.request_test,
        name='request_test',
    ),
    path('<uuid:request_id>/', views.detail, name='detail'),
    path('<uuid:request_id>/start/', views.start, name='start'),
    path('<uuid:request_id>/cancel/', views.cancel, name='cancel'),
]
