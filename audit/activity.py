"""Writing to the activity log."""

from .models import ActivityLog


Action = ActivityLog.Action


def record(action, actor=None, request=None, **details):
    """Add one entry. Passwords must never be passed in details."""

    details['subject'] = str(details.get('subject', ''))[:200]

    return ActivityLog.objects.create(
        action=action,
        actor=actor if actor and actor.is_authenticated else None,
        address=(
            request.META.get('REMOTE_ADDR') or None
            if request is not None else None
        ),
        **details,
    )


def show_value(field, value):
    """A form value as staff see it."""

    if value in (None, ''):
        return 'empty'

    if isinstance(value, bool):
        return 'Yes' if value else 'No'

    if hasattr(field, 'queryset'):
        if not hasattr(value, 'pk'):
            value = field.queryset.filter(pk=value).first()
        return str(value)

    return str(dict(getattr(field, 'choices', ())).get(value, value))


def describe_changes(form, is_new=False):
    """One line for each field changed in a valid model form."""

    lines = []

    for name in form.changed_data:
        if 'password' in name or name not in form.cleaned_data:
            continue

        field = form.fields[name]
        label = field.label or name
        after = show_value(field, form.cleaned_data[name])

        if is_new:
            lines.append(f'{label}: {after}')
        else:
            before = show_value(field, form.initial.get(name))
            lines.append(f'{label}: {before} \u2192 {after}')

    return lines


def record_price(form, actor, is_new, request=None):
    """Record a saved service or medicine price with its old values."""

    lines = describe_changes(form, is_new)

    if lines:
        record(
            Action.PRICE_ADDED if is_new else Action.PRICE_CHANGED,
            actor,
            request,
            subject=form.instance,
            summary='\n'.join(lines),
        )
