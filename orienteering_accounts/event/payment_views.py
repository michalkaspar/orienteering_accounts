from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import TemplateView

from orienteering_accounts.account import perms
from orienteering_accounts.account.models import BankTransaction
from orienteering_accounts.core.mixins import PermissionsRequiredMixin
from orienteering_accounts.event.forms import EventPaymentForm
from orienteering_accounts.event.models import Event, EventPayment
from orienteering_accounts.event.payments import get_debts, get_free_amounts, get_outgoing_transactions


class EventPayments(LoginRequiredMixin, PermissionsRequiredMixin, TemplateView):
    """What the club owes to the organizers of the races and what it has sent."""
    permissions_required = perms.all_bank_transaction_view_perms
    template_name = 'event/payments.html'

    def get_context_data(self, **kwargs):
        synced = Event.objects.filter(balance_total__gt=0, handled=True, cancelled=False)
        years = [day.year for day in synced.dates('date', 'year', order='DESC')]
        requested = self.request.GET.get('year', '')
        year = int(requested) if requested.isdigit() and int(requested) in years else None
        # Without a year the last twelve months, otherwise the page would be empty every January
        events = synced.filter(date__year=year) if year else synced.filter(date__gte=timezone.localdate() - timedelta(days=365))

        debts = get_debts(events)
        unsolved = [debt for debt in debts if not debt.is_solved]
        only_unsolved = 'unsolved' in self.request.GET
        return super().get_context_data(
            **kwargs, debts=unsolved if only_unsolved else debts, unsolved_count=len(unsolved), only_unsolved=only_unsolved,
            years=years, year=year, can_assign=perms.assign_bank_transaction(self.request.user), club_id=settings.CLUB_ID,
        )


class EventPaymentAdd(LoginRequiredMixin, PermissionsRequiredMixin, View):
    permissions_required = perms.bank_transaction_assign_perms

    def _get_debt(self, pk):
        debts = get_debts(Event.objects.filter(pk=pk))
        if not debts or debts[0].event.is_in_foreign_currency:
            raise Http404()  # payments in a foreign currency are not in the IS
        return debts[0]

    def _render(self, debt, error=None):
        transactions = list(get_outgoing_transactions(debt.event).order_by('-date'))
        free = get_free_amounts(transactions)
        choices = [
            {'transaction': t, 'free': free[t.pk], 'suggested': min(free[t.pk], debt.missing) if debt.missing > 0 else free[t.pk]}
            for t in transactions if free[t.pk] > 0
        ]
        # The most similar amounts first
        choices.sort(key=lambda choice: abs(choice['free'] - debt.missing))
        return render(self.request, 'event/payment_add.html', {'debt': debt, 'choices': choices, 'error': error})

    def get(self, request, pk):
        return self._render(self._get_debt(pk))

    @transaction.atomic
    def post(self, request, pk):
        debt = self._get_debt(pk)
        form = EventPaymentForm(request.POST)
        if not form.is_valid():
            return self._render(debt, _('Zadej částku větší než nula.'))
        # The lock keeps two administrators from using the same money twice
        bank_transaction = get_object_or_404(
            BankTransaction.objects.select_for_update(), pk=form.cleaned_data['bank_transaction'], amount__lt=0
        )
        amount = form.cleaned_data['amount']
        if amount > get_free_amounts([bank_transaction])[bank_transaction.pk]:
            return self._render(debt, _('Tolik z téhle platby už nezbývá.'))

        payment, created = EventPayment.objects.get_or_create(
            event=debt.event, bank_transaction=bank_transaction, defaults={'amount': amount, 'is_manual': True}
        )
        if not created:
            payment.amount = amount if payment.is_removed else payment.amount + amount
            payment.is_manual, payment.is_removed = True, False
            payment.save()
        messages.success(request, _('Platba je přiřazená.'))
        return HttpResponseRedirect(reverse('events:payments'))


class EventPaymentRemove(LoginRequiredMixin, PermissionsRequiredMixin, View):
    permissions_required = perms.bank_transaction_assign_perms

    def post(self, request, pk):
        payment = get_object_or_404(EventPayment, pk=pk, is_removed=False)
        payment.is_removed = True
        payment.save(update_fields=['is_removed'])
        messages.success(request, _('Platba je od závodu odebraná.'))
        return HttpResponseRedirect(reverse('events:payments'))
