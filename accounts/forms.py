import hashlib
import logging

from django.conf import settings
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import (
    AuthenticationForm,
    PasswordChangeForm,
)
from django.core.cache import cache
from django.core.exceptions import ValidationError

from audit.activity import Action, record


logger = logging.getLogger('hospital.security')


class LimitedLoginMixin:
    """Refuse sign-ins for a while after repeated wrong passwords."""

    def get_failure_key(self):
        username = self.cleaned_data.get('username', '').strip().lower()
        address = self.request.META.get('REMOTE_ADDR', '')
        digest = hashlib.sha256(f'{username}|{address}'.encode())

        return f'login-failures-{digest.hexdigest()}'

    def record_failure(self, action, summary=''):
        """Note the username only if it exists; it may be a password."""

        username = self.cleaned_data.get('username', '')
        known = get_user_model().objects.filter(username=username).exists()
        record(
            action,
            request=self.request,
            subject=username if known else 'Unknown username',
            summary=summary,
        )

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
                self.record_failure(Action.SIGN_IN_FAILED)

                if failures >= settings.LOGIN_FAILURE_LIMIT:
                    self.record_failure(
                        Action.SIGN_IN_LOCKED,
                        f"For {settings.LOGIN_LOCKOUT_MINUTES} minutes",
                    )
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


class StaffPasswordForm(PasswordChangeForm):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-control'
