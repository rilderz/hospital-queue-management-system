from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.dispatch import receiver

from .activity import Action, record


@receiver(user_logged_in)
def record_sign_in(sender, request, user, **kwargs):
    record(Action.SIGNED_IN, user, request, subject=user.username)


@receiver(user_logged_out)
def record_sign_out(sender, request, user, **kwargs):
    if user is not None:
        record(Action.SIGNED_OUT, user, request, subject=user.username)
