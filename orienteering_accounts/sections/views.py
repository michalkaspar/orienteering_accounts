from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import TemplateView

from orienteering_accounts.account import perms
from orienteering_accounts.account.models import Account
from orienteering_accounts.club_events.models import get_managed_accounts
from orienteering_accounts.core.mixins import PermissionsRequiredMixin
from orienteering_accounts.sections.forms import SectionForm
from orienteering_accounts.sections.plan import get_current_year, get_overview, get_plans


class MySections(LoginRequiredMixin, View):
    """The members confirm or change their sections and those of their children."""

    def get_accounts(self):
        return get_managed_accounts(self.request.user)

    def get_success_url(self):
        return reverse('sections:mine')

    def get(self, request, *args, **kwargs):
        year = get_current_year()
        plans, available = get_plans(self.get_accounts(), year)
        return render(request, 'sections/choose.html', {
            'forms': [SectionForm(plan) for plan in plans], 'available': available, 'year': year,
            'is_confirmed': all(plan.is_chosen for plan in plans), 'own': type(self) is MySections,
        })

    def post(self, request, *args, **kwargs):
        plans, available = get_plans(self.get_accounts(), get_current_year())
        forms = [SectionForm(plan, request.POST) for plan in plans]
        if not available or not all(form.is_valid() for form in forms):
            # Without ORIS the page does not show what would be lost
            messages.error(request, _('Neuložilo se to, ORIS teď neodpovídá. Zkus to za chvíli.')
                           if not available else _('Neuložilo se to, zkus to znovu.'))
            return HttpResponseRedirect(request.path)
        for form in forms:
            form.save(request.user)
        messages.success(request, _('Uloženo, budeme s tím počítat.'))
        return HttpResponseRedirect(self.get_success_url())


class AccountSections(PermissionsRequiredMixin, MySections):
    """The same for any member, done by an administrator."""
    permissions_required = perms.account_edit_perms

    def get_accounts(self):
        return [get_object_or_404(Account, pk=self.kwargs['pk'])]

    def get_success_url(self):
        return reverse('sections:overview')


class SectionsOverview(LoginRequiredMixin, PermissionsRequiredMixin, TemplateView):
    template_name = 'sections/overview.html'
    permissions_required = perms.account_view_perms

    def get_context_data(self, **kwargs):
        year = get_current_year()
        return super().get_context_data(year=year, overview=get_overview(year), **kwargs)
