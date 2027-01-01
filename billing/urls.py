from django.urls import path

from . import views


app_name = 'billing'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('summary/', views.summary, name='summary'),

    path('services/', views.service_list, name='service_list'),
    path('services/add/', views.service_edit, name='service_add'),
    path(
        'services/<uuid:service_id>/edit/',
        views.service_edit,
        name='service_edit',
    ),
    path(
        'services/<uuid:service_id>/toggle/',
        views.service_toggle,
        name='service_toggle',
    ),

    path('patients/', views.patient_search, name='patient_search'),
    path(
        'patients/<uuid:patient_id>/',
        views.patient_billing,
        name='patient_billing',
    ),
    path(
        'visits/<uuid:visit_id>/open/',
        views.open_visit_bill,
        name='open_bill',
    ),

    path('bills/', views.bill_list, name='bill_list'),
    path('bills/<uuid:bill_id>/', views.bill_detail, name='bill_detail'),
    path(
        'bills/<uuid:bill_id>/charges/add/',
        views.add_charge,
        name='add_charge',
    ),
    path(
        'bills/<uuid:bill_id>/tests/<uuid:lab_request_id>/charge/',
        views.add_charge,
        name='charge_test',
    ),
    path(
        'bills/<uuid:bill_id>/medicines/<int:record_id>/charge/',
        views.charge_medicine,
        name='charge_medicine',
    ),
    path(
        'bills/<uuid:bill_id>/payments/add/',
        views.add_payment,
        name='add_payment',
    ),

    path('payments/', views.payment_list, name='payment_list'),
    path(
        'payments/<uuid:payment_id>/receipt/',
        views.receipt,
        name='receipt',
    ),
]
