import hashlib
import logging

from django.conf import settings
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth.forms import AuthenticationForm
from django.core.cache import cache
from django.core.exceptions import ValidationError


logger = logging.getLogger('hospital.security')


class LimitedLoginMixin:
    """Refuse sign-ins for a while after repeated wrong passwords."""

    def get_failure_key(self):
        username = self.cleaned_data.get('username', '').strip().lower()
        address = self.request.META.get('REMOTE_ADDR', '')
        digest = hashlib.sha256(f'{username}|{address}'.encode())

        return f'login-failures-{digest.hexdigest()}'

    def clean(self):
        key = self.get_failure_key()
        failures = cache.get(key, 0)

        # Checked first, so a correct guess is refused as well.
        if failures >= settings.LOGIN_FAILURE_LIMIT:
            raise ValidationError(
                "Too many failed sign-in attempts. Try again in "
                f"{settings.LOGIN_LOCKOUT_MINUTES} minutes."
            )

        try:
            cleaned_data = super().clean()

        except ValidationError:
            # A right password refused for another reason is not a guess.
            if self.user_cache is None:
                failures += 1
                cache.set(key, failures, 60 * settings.LOGIN_LOCKOUT_MINUTES)

                if failures >= settings.LOGIN_FAILURE_LIMIT:
                    logger.warning(
                        "Sign-in locked for username %r from %s.",
                        self.cleaned_data.get('username', ''),
                        self.request.META.get('REMOTE_ADDR', ''),
                    )
            raise

        cache.delete(key)

        return cleaned_data


class StaffLoginForm(LimitedLoginMixin, AuthenticationForm):
    pass


class AdminLoginForm(LimitedLoginMixin, AdminAuthenticationForm):
    pass
