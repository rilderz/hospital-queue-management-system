from django.conf import settings
from django.db import models


class FormSubmission(models.Model):
    """
    A form that has been accepted, identified by the key printed in it.

    The key is unique, so PostgreSQL lets only one copy of a form through
    even when a double click sends two at the same moment.
    """

    key = models.UUIDField(primary_key=True, editable=False)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='+',
    )
    submitted_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return str(self.key)
