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
