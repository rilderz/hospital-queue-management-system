"""Protection against forms sent twice and pages that are out of date."""

import uuid

from django.db import IntegrityError, transaction

from .models import FormSubmission


class RepeatedSubmission(ValueError):
    """The same form was sent twice. The first one was recorded."""

    def __init__(self):
        super().__init__(
            "This form was already submitted, so nothing was added this time."
        )


def claim_submission(key, actor):
    """
    Accept a form once.

    Call this inside the transaction that does the work, before taking any
    other lock. A second copy waits here for the first to commit, then is
    refused. If the first fails, its key is released for another attempt.
    Forms without a key come from pages opened before keys were added.
    """

    if not key:
        return

    try:
        key = uuid.UUID(str(key))
    except ValueError:
        raise ValueError("The form is not valid. Reload the page.")

    try:
        with transaction.atomic():
            FormSubmission.objects.create(key=key, submitted_by=actor)
    except IntegrityError:
        raise RepeatedSubmission


def get_version(record):
    """Changes whenever the record is saved. Empty for an unsaved one."""

    if record is None or record.updated_at is None:
        return ''

    return record.updated_at.isoformat()


def save_if_current(form, seen_version):
    """
    Save a model form, or explain on the form why it was not saved.

    Lock the record first when editing. seen_version is the version the
    page was opened with.
    """

    if not form.is_valid():
        return None

    if seen_version not in (None, get_version(form.instance)):
        form.add_error(
            None,
            "Someone else changed this entry after you opened it. Nothing "
            "was saved. Open it again to see the current details.",
        )
        return None

    try:
        with transaction.atomic():
            return form.save()
    except IntegrityError:
        form.add_error(
            None, "An entry with these details has already been added."
        )
        return None
