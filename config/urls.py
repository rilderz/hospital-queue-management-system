from django.contrib import admin
from django.urls import include, path
from django.shortcuts import redirect

def home(request):
    if request.user.is_authenticated:
        return redirect('staff_dashboard')
    return redirect('staff_login')

urlpatterns = [
    path('', home, name='home'),
    path('admin/', admin.site.urls),
    path('accounts/', include('accounts.urls')),
    path('patients/', include('patients.urls')),
    path('queues/', include('queues.urls')),
    path('clinical/', include('clinical.urls')),
    path('emergency/', include('emergency.urls')),
    path('laboratory/', include('laboratory.urls')),
    path('pharmacy/', include('pharmacy.urls')),
    path('billing/', include('billing.urls')),
    path('reports/', include('audit.urls')),
]