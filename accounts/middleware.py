from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers


class PrivatePagesMiddleware:
    """
    Stop browsers keeping pages shown to signed-in staff.

    Without this, the Back button shows patient records after sign-out.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        if request.user.is_authenticated:
            add_never_cache_headers(response)

        return response


class RequestGuardMiddleware:
    """Turn two kinds of unusable request into pages staff can understand."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # PostgreSQL cannot store or search for this character.
        if has_null_character(request):
            return render(request, '400.html', status=400)

        response = self.get_response(request)

        # Signing in returns staff to the page they wanted. If that was a
        # button, which cannot simply be opened, show their home page.
        if (
            response.status_code == 405
            and request.method == 'GET'
            and reverse('staff_login') in request.META.get(
                'HTTP_REFERER', '')
        ):
            return redirect('staff_dashboard')

        return response


def has_null_character(request):
    if '%00' in request.META.get('QUERY_STRING', ''):
        return True

    return request.method == 'POST' and any(
        '\0' in text
        for name, values in request.POST.lists()
        for text in [name, *values]
    )
