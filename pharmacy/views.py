from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from audit.activity import record_price
from audit.submissions import (
    RepeatedSubmission,
    get_version,
    save_if_current,
)
from clinical.services import get_care_url, is_under_doctor_care
from emergency.models import EmergencyCase
from patients.models import Visit
from queues.cancellation import require_confirmation

from . import services
from .forms import (
    DispenseForm,
    MedicinePriceForm,
    PrescriptionItemFormSet,
)
from .models import DispensingRecord, MedicinePrice, Prescription


def require_pharmacy_role(user, roles):
    if not user.is_active or user.role not in roles:
        raise PermissionDenied(
            "You are not authorized to access prescriptions."
        )


def get_prescriptions():
    """Prescriptions with patient, medicines and an emergency flag."""

    return (
        Prescription.objects
        .select_related('visit__patient', 'prescribed_by')
        .prefetch_related('items')
        .annotate(is_emergency=Exists(
            EmergencyCase.objects.open().filter(
                visit_id=OuterRef('visit_id')
            )
        ))
    )


@login_required
def dashboard(request):
    """Pharmacy worklist. Administrators may look but not dispense."""

    require_pharmacy_role(request.user, ['PHARMACIST', 'ADMIN'])

    prescriptions = get_prescriptions().order_by(
        '-is_emergency', 'prescribed_at',
    )

    return render(
        request,
        'pharmacy/dashboard.html',
        {
            'sections': [
                ('Pending', prescriptions.filter(
                    status=Prescription.Status.PENDING,
                )),
                ('Partially Dispensed', prescriptions.filter(
                    status=Prescription.Status.PARTIAL,
                )),
                ('Completed Today', prescriptions.filter(
                    completed_at__date=timezone.localdate(),
                ).order_by('-completed_at')),
            ],
        },
    )


@login_required
def prescribe(request, visit_id):
    """Write a prescription for the visit being treated."""

    require_pharmacy_role(request.user, ['DOCTOR'])

    visit = get_object_or_404(
        Visit.objects.select_related('patient'), pk=visit_id
    )

    # Say so before the doctor fills in a form that would be refused.
    if request.method != 'POST' and not is_under_doctor_care(
        visit, request.user,
    ):
        messages.error(
            request,
            "Medicines can be prescribed only while the patient is in an "
            "OPD consultation or has an open emergency case.",
        )
        return redirect('patient_detail', pk=visit.patient_id)

    formset = PrescriptionItemFormSet(request.POST or None)

    if request.method == 'POST' and formset.is_valid():
        try:
            prescription = services.create_prescription(
                visit_id=visit.pk,
                items=[
                    form.cleaned_data
                    for form in formset if form.has_changed()
                ],
                actor=request.user,
                submission_key=request.POST.get('submission_key'),
            )

        except RepeatedSubmission as error:
            messages.warning(request, str(error))
            return redirect(get_care_url(visit))

        except (ValueError, PermissionError) as error:
            messages.error(request, str(error))

        else:
            messages.success(
                request,
                f"Prescription {prescription.prescription_number} sent "
                f"to the pharmacy.",
            )
            return redirect(get_care_url(visit))

    return render(
        request,
        'pharmacy/prescribe.html',
        {
            'formset': formset,
            'visit': visit,
            'patient': visit.patient,
            'prescriptions': visit.prescriptions.prefetch_related('items'),
            'care_url': get_care_url(visit),
        },
    )


@login_required
def detail(request, prescription_id):
    """Show a prescription. Pharmacists dispense from here."""

    require_pharmacy_role(
        request.user, ['PHARMACIST', 'DOCTOR', 'ADMIN']
    )

    prescription = get_object_or_404(
        get_prescriptions(), pk=prescription_id
    )
    can_dispense = (
        request.user.role == 'PHARMACIST'
        and prescription.status in [
            Prescription.Status.PENDING,
            Prescription.Status.PARTIAL,
        ]
    )
    form = DispenseForm(
        request.POST if request.method == 'POST' else None,
        items=prescription.items.all(),
    )

    if request.method == 'POST':
        require_pharmacy_role(request.user, ['PHARMACIST'])

        if form.is_valid():
            try:
                updated = services.dispense(
                    prescription.pk,
                    form.get_quantities(),
                    form.cleaned_data['note'],
                    request.user,
                    form.get_medicines(),
                    form.get_seen_dispensed(),
                )

            except (ValueError, PermissionError) as error:
                messages.error(request, str(error))

            else:
                messages.success(
                    request,
                    f"Medicines recorded. Prescription is now "
                    f"{updated.get_status_display().lower()}.",
                )

            # Reload either way, so remaining quantities are current.
            return redirect(
                'pharmacy:detail', prescription_id=prescription.pk
            )

    return render(
        request,
        'pharmacy/detail.html',
        {
            'prescription': prescription,
            'patient': prescription.visit.patient,
            'form': form,
            'can_dispense': can_dispense,
            'can_cancel': (
                request.user.role == 'DOCTOR'
                and prescription.prescribed_by_id == request.user.pk
                and prescription.status == Prescription.Status.PENDING
            ),
            'records': (
                DispensingRecord.objects
                .filter(item__prescription=prescription)
                .select_related('item', 'dispensed_by')
            ),
        },
    )


@login_required
@require_POST
def cancel(request, prescription_id):
    require_pharmacy_role(request.user, ['DOCTOR'])

    try:
        require_confirmation(request.POST)
        prescription = services.cancel_prescription(
            prescription_id, request.POST.get('reason', ''), request.user
        )
        messages.success(
            request,
            f"Prescription {prescription.prescription_number} has been "
            f"cancelled.",
        )

    except (ValueError, PermissionError) as error:
        messages.error(request, str(error))

    return redirect('pharmacy:detail', prescription_id=prescription_id)


# ============================================================
# MEDICINE PRICE LIST
# ============================================================

@login_required
def price_list(request):
    """Medicine prices. Only administrators may change them."""

    require_pharmacy_role(
        request.user, ['ADMIN', 'PHARMACIST', 'CASHIER']
    )

    query = request.GET.get('q', '').strip()
    medicines = MedicinePrice.objects.all()

    if query:
        medicines = medicines.filter(
            Q(name__icontains=query) | Q(dosage__icontains=query)
        )

    return render(
        request,
        'pharmacy/price_list.html',
        {
            'medicines': medicines,
            'query': query,
            'can_manage': request.user.role == 'ADMIN',
        },
    )


@login_required
@transaction.atomic
def price_edit(request, medicine_id=None):
    """Add a medicine price, or edit one. Past charges keep theirs."""

    require_pharmacy_role(request.user, ['ADMIN'])

    medicine = (
        get_object_or_404(
            MedicinePrice.objects.select_for_update(), pk=medicine_id
        )
        if medicine_id else None
    )
    seen_version = request.POST.get('seen_version')
    opened_version = get_version(medicine)
    form = MedicinePriceForm(request.POST or None, instance=medicine)

    if request.method == 'POST':
        saved = save_if_current(form, seen_version)

        if saved:
            record_price(form, request.user, medicine is None, request)
            messages.success(request, f"{saved} saved.")
            return redirect('pharmacy:price_list')

    return render(
        request,
        'billing/catalogue_form.html',
        {
            'form': form,
            'title': (
                'Edit Medicine Price' if medicine else 'Add Medicine Price'
            ),
            'back_url': 'pharmacy:price_list',
            'seen_version': (
                opened_version if seen_version is None else seen_version
            ),
        },
    )
