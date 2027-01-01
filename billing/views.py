from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from audit.activity import Action, record, record_price
from audit.submissions import get_version, save_if_current
from laboratory.models import LabRequest
from patients.models import Patient, Visit
from patients.search import match_patient
from pharmacy.services import match_medicine

from . import services
from .forms import (
    ChargeForm,
    MedicineChargeForm,
    PaymentForm,
    ServicePriceForm,
)
from .models import Bill, BillItem, Payment, ServicePrice


VIEW_ROLES = ['CASHIER', 'ADMIN']


def require_billing_role(user, roles=VIEW_ROLES):
    if not user.is_active or user.role not in roles:
        raise PermissionDenied("You are not authorized to access billing.")


def paginate(request, queryset):
    return Paginator(queryset, 25).get_page(request.GET.get('page'))


def get_bills():
    return Bill.objects.select_related('visit__patient', 'created_by')


def get_payments():
    return Payment.objects.select_related(
        'bill__visit__patient', 'received_by'
    )


# ============================================================
# DASHBOARD AND SUMMARY
# ============================================================

def get_totals():
    return Bill.objects.aggregate(
        bill_count=Count('pk'),
        unpaid=Count('pk', filter=Q(status=Bill.Status.UNPAID)),
        partial=Count('pk', filter=Q(status=Bill.Status.PARTIALLY_PAID)),
        paid=Count('pk', filter=Q(status=Bill.Status.PAID)),
        charged=Sum('total_charges', default=0),
        received=Sum('total_paid', default=0),
        outstanding=Sum('total_charges', default=0)
        - Sum('total_paid', default=0),
    )


@login_required
def dashboard(request):
    require_billing_role(request.user)

    awaiting = services.get_visits_awaiting_charges()

    return render(
        request,
        'billing/dashboard.html',
        {
            'totals': get_totals(),
            'received_today': Payment.objects.filter(
                paid_at__date=timezone.localdate(),
            ).aggregate(total=Sum('amount', default=0))['total'],
            'awaiting_count': awaiting.count(),
            'awaiting': (
                awaiting.select_related('patient', 'bill')
                .order_by('visit_date')[:25]
            ),
            'consultations': (
                services.get_uncharged_consultations()
                .select_related('patient', 'bill')
                .order_by('completed_at')[:25]
            ),
            'consultation_days': services.CONSULTATION_REMINDER_DAYS,
            'can_charge': request.user.role == 'CASHIER',
        },
    )


@login_required
def summary(request):
    """Financial summary and recent activity for administrators."""

    require_billing_role(request.user, ['ADMIN'])

    today = timezone.localdate()
    payments = Payment.objects.order_by()
    this_month = payments.filter(
        paid_at__date__gte=today.replace(day=1),
    )
    methods = dict(Payment.Method.choices)
    categories = dict(ServicePrice.Category.choices)

    return render(
        request,
        'billing/summary.html',
        {
            'totals': get_totals(),
            'received_today': payments.filter(
                paid_at__date=today,
            ).aggregate(total=Sum('amount', default=0))['total'],
            'received_month': this_month.aggregate(
                total=Sum('amount', default=0),
            )['total'],
            'by_method': [
                (methods[row['method']], row['count'], row['total'])
                for row in payments.values('method').annotate(
                    count=Count('pk'), total=Sum('amount'),
                ).order_by('method')
            ],
            # Charges without a catalogue service are medicines.
            'by_category': [
                (
                    categories.get(row['service__category'], 'Medicines'),
                    row['count'],
                    row['total'],
                )
                for row in BillItem.objects.order_by()
                .values('service__category').annotate(
                    count=Count('pk'), total=Sum('amount'),
                ).order_by('service__category')
            ],
            'recent_charges': BillItem.objects.select_related(
                'bill', 'added_by',
            ).order_by('-added_at', '-id')[:20],
            'recent_payments': get_payments()[:20],
        },
    )


# ============================================================
# SERVICE PRICE CATALOGUE
# ============================================================

@login_required
def service_list(request):
    """The catalogue. Only administrators may change it."""

    require_billing_role(request.user)

    query = request.GET.get('q', '').strip()
    category = request.GET.get('category', '')
    prices = ServicePrice.objects.all()

    if query:
        prices = prices.filter(
            Q(code__icontains=query)
            | Q(name__icontains=query)
            | Q(description__icontains=query)
        )

    if category in ServicePrice.Category.values:
        prices = prices.filter(category=category)

    return render(
        request,
        'billing/service_list.html',
        {
            'page': paginate(request, prices),
            'query': query,
            'category': category,
            'categories': ServicePrice.Category.choices,
            'can_manage': request.user.role == 'ADMIN',
        },
    )


@login_required
@transaction.atomic
def service_edit(request, service_id=None):
    """Add a service, or edit one. Existing charges keep their price."""

    require_billing_role(request.user, ['ADMIN'])

    service = (
        get_object_or_404(
            ServicePrice.objects.select_for_update(), pk=service_id
        )
        if service_id else None
    )
    seen_version = request.POST.get('seen_version')
    opened_version = get_version(service)
    form = ServicePriceForm(
        request.POST if request.method == 'POST' else None,
        instance=service,
    )

    if request.method == 'POST':
        saved = save_if_current(form, seen_version)

        if saved:
            record_price(form, request.user, service is None, request)
            messages.success(request, f"{saved} saved.")
            return redirect('billing:service_list')

    return render(
        request,
        'billing/catalogue_form.html',
        {
            'form': form,
            'title': (
                'Edit Service Price' if service else 'Add Service Price'
            ),
            'back_url': 'billing:service_list',
            'seen_version': (
                opened_version if seen_version is None else seen_version
            ),
        },
    )


@login_required
@require_POST
@transaction.atomic
def service_toggle(request, service_id):
    """Make a service available or unavailable for new charges."""

    require_billing_role(request.user, ['ADMIN'])

    service = get_object_or_404(
        ServicePrice.objects.select_for_update(), pk=service_id
    )
    was_active = service.is_active

    # The button says which state it sets, so two administrators pressing
    # "Deactivate" cannot switch the service back on.
    wanted = request.POST.get('activate')
    service.is_active = (
        wanted == 'yes' if wanted in ('yes', 'no') else not service.is_active
    )
    service.save(update_fields=['is_active', 'updated_at'])

    if service.is_active != was_active:
        record(
            Action.PRICE_CHANGED, request.user, request, subject=service,
            summary='Activated' if service.is_active else 'Deactivated',
        )
    messages.success(
        request,
        f"{service.name} is now "
        f"{'active' if service.is_active else 'inactive'}.",
    )

    return redirect('billing:service_list')


# ============================================================
# FINDING PATIENTS AND BILLS
# ============================================================

@login_required
def patient_search(request):
    require_billing_role(request.user)

    query = request.GET.get('q', '').strip()
    patients = Patient.objects.none()

    if query:
        patients = Patient.objects.order_by('last_name', 'first_name', 'pk')

        for word in query.split():
            patients = patients.filter(
                match_patient(word)
                | Q(pk__in=Visit.objects.filter(
                    Q(visit_number__icontains=word)
                    | Q(bill__bill_number__icontains=word)
                ).values('patient'))
            )

    return render(
        request,
        'billing/patient_search.html',
        {'query': query, 'page': paginate(request, patients)},
    )


@login_required
def patient_billing(request, patient_id):
    """A patient's visits, open or closed, with their bills."""

    require_billing_role(request.user)

    patient = get_object_or_404(Patient, pk=patient_id)

    return render(
        request,
        'billing/patient_billing.html',
        {
            'patient': patient,
            'visits': (
                patient.visits.select_related('bill')
                .order_by('-visit_date')
            ),
            'can_charge': request.user.role == 'CASHIER',
        },
    )


@login_required
@require_POST
def open_visit_bill(request, visit_id):
    require_billing_role(request.user, ['CASHIER'])

    visit = get_object_or_404(Visit, pk=visit_id)
    bill = services.open_bill(visit.pk, request.user)

    return redirect('billing:bill_detail', bill_id=bill.pk)


@login_required
def bill_list(request):
    require_billing_role(request.user)

    query = request.GET.get('q', '').strip()
    status = request.GET.get('status', '')
    bills = get_bills()

    if query:
        bills = bills.filter(
            Q(bill_number__icontains=query)
            | Q(visit__visit_number__icontains=query)
            | Q(visit__patient__patient_number__icontains=query)
        )

    if status in Bill.Status.values:
        bills = bills.filter(status=status)

    return render(
        request,
        'billing/bill_list.html',
        {
            'page': paginate(request, bills),
            'query': query,
            'status': status,
            'statuses': Bill.Status.choices,
        },
    )


@login_required
def bill_detail(request, bill_id):
    require_billing_role(request.user)

    bill = get_object_or_404(get_bills(), pk=bill_id)
    medicines = [
        (record, MedicineChargeForm(
            initial={'medicine': match_medicine(record.item)},
            auto_id=f'medicine_{record.pk}',
        ))
        for record in services.get_uncharged_medicines().filter(
            item__prescription__visit=bill.visit_id,
        ).select_related('item')
    ]

    return render(
        request,
        'billing/bill_detail.html',
        {
            'bill': bill,
            'patient': bill.visit.patient,
            'items': bill.items.select_related('added_by'),
            'payments': bill.payments.select_related('received_by'),
            'uncharged_tests': services.get_uncharged_tests().filter(
                visit=bill.visit_id,
            ),
            'uncharged_medicines': medicines,
            'consultation_uncharged': (
                services.get_uncharged_consultations()
                .filter(pk=bill.visit_id).exists()
            ),
            'can_charge': request.user.role == 'CASHIER',
        },
    )


# ============================================================
# CHARGES
# ============================================================

@login_required
def add_charge(request, bill_id, lab_request_id=None):
    """Choose a service, review the calculated amount, then confirm."""

    require_billing_role(request.user, ['CASHIER'])

    bill = get_object_or_404(get_bills(), pk=bill_id)
    lab_request = (
        get_object_or_404(
            LabRequest, pk=lab_request_id, visit=bill.visit_id
        )
        if lab_request_id else None
    )
    form = ChargeForm(
        request.POST if request.method == 'POST' else None,
        lab_request=lab_request,
    )
    review = None

    if request.method == 'POST' and form.is_valid():
        data = form.cleaned_data

        if data['expected_price'] is None:
            review = {
                **data,
                'amount': data['service'].unit_price * data['quantity'],
            }

        else:
            try:
                item = services.add_service_charge(
                    bill.pk,
                    data['service'].pk,
                    data['quantity'],
                    actor=request.user,
                    expected_price=data['expected_price'],
                    submission_key=data['submission_key'],
                    lab_request_id=lab_request_id,
                )

            except services.DuplicateSubmission as error:
                messages.warning(request, str(error))
                return redirect('billing:bill_detail', bill_id=bill.pk)

            except (ValueError, PermissionError) as error:
                form.add_error(None, str(error))

            else:
                messages.success(
                    request,
                    f"{item.description} added: KES {item.amount:,.2f}.",
                )
                return redirect('billing:bill_detail', bill_id=bill.pk)

    return render(
        request,
        'billing/add_charge.html',
        {
            'bill': bill,
            'patient': bill.visit.patient,
            'lab_request': lab_request,
            'form': form,
            'review': review,
        },
    )


@login_required
@require_POST
def charge_medicine(request, bill_id, record_id):
    """Price medicine that was dispensed without a price."""

    require_billing_role(request.user, ['CASHIER'])

    bill = get_object_or_404(Bill, pk=bill_id)
    form = MedicineChargeForm(request.POST)

    if not form.is_valid():
        messages.error(request, "Select the medicine from the price list.")

    else:
        try:
            item = services.price_dispensing(
                bill.pk,
                record_id,
                form.cleaned_data['medicine'],
                request.user,
            )
            messages.success(
                request,
                f"{item.description} added: KES {item.amount:,.2f}.",
            )

        except (ValueError, PermissionError) as error:
            messages.error(request, str(error))

    return redirect('billing:bill_detail', bill_id=bill.pk)


# ============================================================
# PAYMENTS AND RECEIPTS
# ============================================================

@login_required
def add_payment(request, bill_id):
    require_billing_role(request.user, ['CASHIER'])

    bill = get_object_or_404(get_bills(), pk=bill_id)

    if request.method != 'POST' and bill.balance <= 0:
        messages.info(request, "This bill has no outstanding balance.")
        return redirect('billing:bill_detail', bill_id=bill.pk)

    form = PaymentForm(request.POST if request.method == 'POST' else None)

    if request.method == 'POST' and form.is_valid():
        data = form.cleaned_data

        try:
            payment = services.record_payment(
                bill.pk,
                data['amount'],
                data['method'],
                actor=request.user,
                reference=data['reference'],
                notes=data['notes'],
                submission_key=data['submission_key'],
            )

        except services.DuplicateSubmission as error:
            messages.warning(request, str(error))
            return redirect('billing:receipt', payment_id=error.record.pk)

        except (ValueError, PermissionError) as error:
            form.add_error(None, str(error))

        else:
            messages.success(
                request,
                f"Payment of KES {payment.amount:,.2f} recorded.",
            )
            return redirect('billing:receipt', payment_id=payment.pk)

    return render(
        request,
        'billing/add_payment.html',
        {
            'bill': bill,
            'patient': bill.visit.patient,
            'form': form,
        },
    )


@login_required
def payment_list(request):
    """Payment history. An exact receipt number opens the receipt."""

    require_billing_role(request.user)

    query = request.GET.get('q', '').strip()
    method = request.GET.get('method', '')
    payments = get_payments()

    if query:
        exact = payments.filter(receipt_number__iexact=query).first()

        if exact is not None:
            return redirect('billing:receipt', payment_id=exact.pk)

        payments = payments.filter(
            Q(receipt_number__icontains=query)
            | Q(reference__icontains=query)
            | Q(bill__bill_number__icontains=query)
            | Q(bill__visit__visit_number__icontains=query)
            | Q(bill__visit__patient__patient_number__icontains=query)
        )

    if method in Payment.Method.values:
        payments = payments.filter(method=method)

    return render(
        request,
        'billing/payment_list.html',
        {
            'page': paginate(request, payments),
            'query': query,
            'method': method,
            'methods': Payment.Method.choices,
        },
    )


@login_required
def receipt(request, payment_id):
    require_billing_role(request.user)

    payment = get_object_or_404(get_payments(), pk=payment_id)

    return render(
        request,
        'billing/receipt.html',
        {
            'payment': payment,
            'bill': payment.bill,
            'visit': payment.bill.visit,
            'patient': payment.bill.visit.patient,
            'hospital_name': settings.HOSPITAL_NAME,
        },
    )
