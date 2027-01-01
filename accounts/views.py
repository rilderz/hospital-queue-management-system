from django.contrib.auth import login
from django.contrib.auth import logout
from django.contrib.auth.forms import AuthenticationForm
from django.shortcuts import redirect
from django.shortcuts import render
from django.views.decorators.http import require_POST
from django.contrib.auth.decorators import login_required

from .dashboards import get_dashboard


def staff_login(request):
    if request.user.is_authenticated:
        return redirect('staff_dashboard')

    form = AuthenticationForm(request, data=request.POST or None)

    if request.method == 'POST' and form.is_valid():
        login(request, form.get_user())
        return redirect('staff_dashboard')

    return render(
        request,
        'accounts/login.html',
        {'form': form},
    )

@require_POST
def staff_logout(request):
    logout(request)
    return redirect('staff_login')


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
