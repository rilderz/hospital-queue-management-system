from django.urls import path

from . import views


app_name = 'reports'

urlpatterns = [
    path('', views.report, name='index'),
    path('<slug:name>/', views.report, name='report'),
    path('<slug:name>/<slug:section_key>.csv', views.export, name='export'),
]
