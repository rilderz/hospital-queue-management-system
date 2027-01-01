from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from audit.activity import Action, record

from .dashboards import get_dashboard
from .forms import StaffLoginForm, StaffPasswordForm


def get_next_page(request):
    """The page staff asked for before signing in, if it is ours."""

    target = request.POST.get('next') or request.GET.get('next') or ''

    if url_has_allowed_host_and_scheme(
        target, {request.get_host()}, request.is_secure(),
    ):
        return target

    return settings.LOGIN_REDIRECT_URL


def staff_login(request):
    if request.user.is_authenticated:
        return redirect('staff_dashboard')

    form = StaffLoginForm(request, data=request.POST or None)

    if request.method == 'POST' and form.is_valid():
        login(request, form.get_user())
        return redirect(get_next_page(request))

    return render(
        request,
        'accounts/login.html',
        {'form': form, 'next': get_next_page(request)},
    )


@require_POST
def staff_logout(request):
    logout(request)
    return redirect('staff_login')


@login_required
def change_password(request):
    """Staff change their own password. Other sessions are signed out."""

    form = StaffPasswordForm(request.user, request.POST or None)

    if request.method == 'POST' and form.is_valid():
        form.save()
        update_session_auth_hash(request, form.user)
        record(
            Action.PASSWORD_CHANGED, request.user, request,
            subject=request.user.username,
        )
        messages.success(request, "Your password has been changed.")
        return redirect('staff_dashboard')

    return render(request, 'accounts/change_password.html', {'form': form})


@login_required
def staff_dashboard(request):
    user = request.user

    role_destinations = {
        'ADMIN': 'System Administration',
        'RECEPTIONIST': 'Patient Registration',
        'NURSE': 'Triage and Patient Assessment',
        'DOCTOR': 'Clinical Consultations',
        'LABORATORY': 'Laboratory Services',
        'PHARMACIST': 'Pharmacy Services',
        'CASHIER': 'Billing and Payments',
        'QUEUE_MANAGER': 'Queue Management',
        'AUDITOR': 'Audit and Reports',
    }

    stats, tables = get_dashboard(user)

    return render(
        request,
        'accounts/dashboard.html',
        {
            'user': user,
            'stats': stats,
            'tables': tables,
            'role_title': role_destinations.get(
                user.role,
                'Staff Dashboard'
            ),
        },
    )
