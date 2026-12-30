import uuid
from datetime import timedelta

import requests
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Max, QuerySet
from django.template.loader import render_to_string
from django.utils import timezone
from django.views import View
from django.views.generic import ListView, DetailView
from django_filters.views import FilterView
from django.urls import reverse
from django.http import HttpResponse, HttpResponseRedirect, Http404, JsonResponse
from django.shortcuts import render, get_object_or_404

from orienteering_accounts.account.models import Account
from orienteering_accounts.entry.models import EntryCost
from orienteering_accounts.event.filters import EventFilter
from orienteering_accounts.event.forms import EventForm, LeaderRuleFormSet, SettlementForm
from orienteering_accounts.event.models import Event, EventLeaderRule
from orienteering_accounts.event.settlement import Settlement
from orienteering_accounts.account import perms
from orienteering_accounts.core.mixins import PermissionsRequiredMixin, has_any_permission
from orienteering_accounts.oris.client import ORISClient, ORISRateLimitExceeded

from django.utils.translation import ugettext_lazy as _


class EventList(LoginRequiredMixin, PermissionsRequiredMixin, FilterView):
    permissions_required = perms.event_view_perms
    template_name = 'event/list.html'
    filterset_class = EventFilter

    def get_queryset(self) -> QuerySet[Event]:
        return Event.objects.filter(
            date__gte=timezone.now() - timedelta(days=180)
        ).order_by('-date')


class EventDetail(LoginRequiredMixin, PermissionsRequiredMixin, View):
    permissions_required = perms.event_view_perms

    def get(self, request, pk):
        event = get_object_or_404(Event, pk=pk)
        form = EventForm(instance=event)
        return render(request, 'event/event_detail.html', {
            'event': event,
            'form': form
        })

    def post(self, request, pk):
        if not has_any_permission(request.user, perms.event_edit_perms):
            raise PermissionDenied
        event = get_object_or_404(Event, pk=pk)
        form = EventForm(request.POST, instance=event)
        if not form.is_valid():
            return render(request, 'event/event_detail.html', {
                'event': event,
                'form': form
            })
        event = form.save()
        if event.leader:
            event.leader.ensure_leader_key()
        if 'leader' in form.changed_data and event.leader:
            event.send_leader_assigned_email()
        elif 'handled' in form.changed_data and event.handled:
            event.assign_leader_by_rules()
        messages.add_message(
            self.request,
            messages.SUCCESS,
            _('Uloženo')
        )
        return HttpResponseRedirect(reverse('events:list'))


class LeaderRules(LoginRequiredMixin, PermissionsRequiredMixin, View):
    """Rules that choose the leader of a race once it starts to be handled."""
    permissions_required = perms.event_edit_perms

    def _render(self, formset):
        return render(self.request, 'event/leader_rules.html', {
            'formset': formset,
            'events_without_leader': Event.get_events_without_leader(),
        })

    def get(self, request):
        return self._render(LeaderRuleFormSet(queryset=EventLeaderRule.objects.all()))

    def post(self, request):
        if 'apply' in request.POST:
            count = sum(event.assign_leader_by_rules() for event in Event.get_events_without_leader())
            messages.success(request, _('Vedoucí doplněni, počet závodů: %(count)s') % {'count': count})
            return HttpResponseRedirect(reverse('events:leader_rules'))

        formset = LeaderRuleFormSet(request.POST, queryset=EventLeaderRule.objects.all())
        if not formset.is_valid():
            return self._render(formset)
        formset.save()
        messages.success(request, _('Pravidla jsou uložená. Platí pro závody, které IS začne zpracovávat od teď.'))
        return HttpResponseRedirect(reverse('events:leader_rules'))


class EventEntries(LoginRequiredMixin, PermissionsRequiredMixin, View):
    permissions_required = perms.event_view_perms

    def get(self, request, pk):
        event = get_object_or_404(Event, pk=pk)
        return render(request, 'event/event_entries.html', {
            'event': event,
            'email_recipients': ', '.join(filter(None, event.racing_entries.values_list('account__email', flat=True)))
        })


def get_event_for_leader_key(pk, key):
    event = get_object_or_404(Event, pk=pk)
    if event.leader_id is None:
        raise Http404()
    # The key is not unique, so match it against the event's leader instead of looking the key up alone.
    if not Account.objects.filter(pk=event.leader_id, leader_key=key).exists():
        raise Http404()
    return event


class EventEntriesPreview(View):

    def get(self, request, pk, key):
        event = get_event_for_leader_key(pk, key)

        return render(request, 'event/event_entries_preview.html', {
            'event': event,
            'email_recipients': ', '.join(filter(None, event.racing_entries.values_list('account__email', flat=True)))
        })


class EventBills(View):
    """
    The leader fills in the shared costs, the page asks for the amounts of the people (?preview) after every change.
    """

    def dispatch(self, request, *args, **kwargs):
        self.event = get_event_for_leader_key(kwargs['pk'], kwargs['key'])
        if self.event.has_bills_without_costs:
            # Solved before the costs were recorded: a new settlement would change amounts already paid
            return render(request, 'event/event_bills_old.html', {'event': self.event})
        return super().dispatch(request, *args, **kwargs)

    def _render(self, form: SettlementForm):
        settlement = form.get_settlement()
        return render(self.request, 'event/event_bills.html', {
            'event': self.event,
            'version': self._get_version(),
            'form': form,
            'settlement': settlement,
            'event_balance': self._get_event_balance(settlement),
        })

    def _get_version(self) -> str:
        """Changes with every saving, because the lines of the settlement are always created again."""
        return str(EntryCost.objects.filter(entry__event=self.event).aggregate(last=Max('pk'))['last'] or 0)

    def _get_event_balance(self, settlement: Settlement):
        """Balance in ORIS, only when it differs from the entry fees here."""
        if self.event.is_relay:
            return None  # ORIS gives the fee of the whole team
        try:
            balance = ORISClient.get_club_event_balance(self.event.oris_id)
        except (requests.RequestException, ORISRateLimitExceeded):
            return None
        return balance if balance and abs(settlement.oris_total - balance.to_be_paid) > 1 else None

    def get(self, request, pk, key):
        if 'without_results' not in request.GET and self.event.is_waiting_for_results:
            return render(request, 'event/event_bills_no_results.html', {'event': self.event})
        return self._render(SettlementForm(self.event))

    @transaction.atomic
    def post(self, request, pk, key):
        form = SettlementForm(self.event, request.POST)

        if 'preview' in request.GET:
            settlement = form.get_settlement()
            return JsonResponse({
                'people': render_to_string(
                    'event/includes/settlement_people.html', {'event': self.event, 'settlement': settlement}, request
                ),
                'costs': settlement.shared_cost_summaries,
            })

        # A double click or a page from before the last saving would add the shared costs once more
        Event.objects.select_for_update().get(pk=self.event.pk)
        if request.POST.get('version', self._get_version()) != self._get_version():
            messages.warning(request, _('Vyúčtování už mezitím někdo uložil. Tady je uložený stav, svoje změny zkontroluj a případně zadej znovu.'))
            return HttpResponseRedirect(request.path)

        if not form.is_valid():
            return self._render(form)

        close = 'draft' not in request.POST
        form.save(close=close)
        if close or self.event.bills_solved:
            return HttpResponseRedirect(reverse('events:bills_success', args=[self.event.pk, key]))
        messages.success(request, _('Rozpracované vyúčtování je uložené. Členům se zatím nic nestrhlo.'))
        return HttpResponseRedirect(request.get_full_path())


class EventBillsSuccess(View):

    def get(self, request, pk, key):
        event = get_event_for_leader_key(pk, key)

        if not event.bills_solved:
            raise Http404()

        return render(request, 'event/event_bills_success.html', {
            'event': event,
            'can_view_events': request.user.is_authenticated and has_any_permission(request.user, perms.event_view_perms),
        })
