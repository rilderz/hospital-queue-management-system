import csv

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, StreamingHttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_safe

from .forms import PeriodForm
from .reports import REPORTS, ROWS_ON_SCREEN, Period


REPORT_ROLES = ['ADMIN', 'AUDITOR']


class Echo:
    """Lets csv.writer hand each line straight to the response."""

    def write(self, value):
        return value


def require_report_role(user):
    if not user.is_active or user.role not in REPORT_ROLES:
        raise PermissionDenied("You are not authorized to view reports.")


def get_report(name):
    if name not in REPORTS:
        raise Http404("There is no such report.")

    return REPORTS[name]


def get_form(request):
    return PeriodForm(
        request.GET if 'period' in request.GET else {'period': '30days'}
    )


@login_required
@require_safe
def report(request, name='patients'):
    require_report_role(request.user)

    title, build = get_report(name)
    form = get_form(request)
    period = None
    tables = []

    if form.is_valid():
        period = Period(*form.get_dates())
        tables = [
            {
                'section': section,
                'rows': section.shown(),
                'count': section.count(),
            }
            for section in build(period)
        ]

    return render(
        request,
        'audit/report.html',
        {
            'name': name,
            'title': title,
            'reports': [(key, value[0]) for key, value in REPORTS.items()],
            'form': form,
            'period': period,
            'tables': tables,
            'limit': ROWS_ON_SCREEN,
        },
    )


@login_required
@require_safe
def export(request, name, section_key):
    """Download one table of a report, for the same dates, as CSV."""

    require_report_role(request.user)

    _, build = get_report(name)
    form = get_form(request)

    if not form.is_valid():
        raise Http404("Those report dates are not valid.")

    period = Period(*form.get_dates())
    section = next(
        (item for item in build(period) if item.key == section_key), None
    )

    if section is None:
        raise Http404("There is no such report table.")

    def lines():
        writer = csv.writer(Echo())
        yield '\ufeff'  # So Excel reads accented names correctly.

        for row in section.exported():
            yield writer.writerow(row)

    response = StreamingHttpResponse(
        lines(), content_type='text/csv; charset=utf-8',
    )
    response['Content-Disposition'] = (
        f'attachment; filename="{name}-{section_key}-'
        f'{period.first}-to-{period.last}.csv"'
    )

    return response
