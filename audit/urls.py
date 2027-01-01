from django.urls import path

from . import views


app_name = 'reports'

urlpatterns = [
    path('', views.report, name='index'),
    path('audit-trail/', views.audit_trail, name='audit_trail'),
    path(
        'audit-trail/<slug:source>/',
        views.audit_trail,
        name='audit_trail_source',
    ),
    path('<slug:name>/', views.report, name='report'),
    path('<slug:name>/<slug:section_key>.csv', views.export, name='export'),
]
