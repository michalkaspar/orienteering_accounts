import logging
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core import signing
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
from orienteering_accounts.event import payment_orders
from orienteering_accounts.event.forms import EventPaymentForm, EventPaymentOrderForm
from orienteering_accounts.event.models import Event, EventPayment, EventPaymentOrder
from orienteering_accounts.event.payments import get_debts, get_free_amounts, get_outgoing_transactions

logger = logging.getLogger(__name__)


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
            years=years, year=year, can_assign=perms.assign_bank_transaction(self.request.user),
            has_treasurer=bool(settings.EVENT_PAYMENT_TREASURER_EMAILS), club_id=settings.CLUB_ID,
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


class EventPaymentOrderCreate(LoginRequiredMixin, PermissionsRequiredMixin, View):
    """The administrator checks the order to pay a race and sends it to the treasurer."""
    permissions_required = perms.bank_transaction_assign_perms

    def dispatch(self, request, *args, **kwargs):
        self.event = get_object_or_404(Event, pk=kwargs['pk'], handled=True, cancelled=False)
        return super().dispatch(request, *args, **kwargs)

    def _load(self):
        self.is_fresh = payment_orders.refresh_balance(self.event, max_age=timedelta(minutes=1))
        self.debt = payment_orders.get_debt(self.event)
        self.orders = list(self.event.payment_orders_together)
        self.to_pay = self.debt.to_pay if self.debt else 0
        self.seen = f'{self.to_pay}/{len(self.orders)}'
        self.leaders = payment_orders.get_leaders(self.event)
        self.entered = payment_orders.get_entered(self.event)

    def _render(self, error=None, note=None, kind=None, leaders=None, entered=None):
        if note is None:
            note = _('Ahoj,\nprosím o zaplacení startovného.\nDíky, %(name)s') % {'name': self.request.user.first_name}
        return render(self.request, 'event/payment_order.html', {
            'event': self.event, 'debt': self.debt, 'to_pay': self.to_pay, 'orders': self.orders, 'seen': self.seen,
            'is_fresh': self.is_fresh, 'error': error, 'note': note, 'kind': kind or payment_orders.get_default_kind(self.event, self.request.user),
            'kinds': [choice for choice in EventPaymentOrder.Kind.choices if choice[0] != EventPaymentOrder.Kind.SKIPPED],
            'groups': [
                ('leaders', EventPaymentOrder.Kind.LEADER, self._people(self.leaders, leaders)),
                ('entered', EventPaymentOrder.Kind.ENTERED, self._people(self.entered, entered)),
            ],
            'treasurer': ', '.join(settings.EVENT_PAYMENT_TREASURER_EMAILS),
            'preview': payment_orders.render_order(self.debt, self.event, note) if self.to_pay else None,
        })

    @staticmethod
    def _people(accounts, checked):
        return [(account, checked is None or account.pk in checked) for account in accounts]

    def get(self, request, pk):
        self._load()
        return self._render()

    @transaction.atomic
    def post(self, request, pk):
        # The lock keeps a double click from sending the order twice
        Event.objects.select_for_update().get(pk=pk)
        self._load()
        form = EventPaymentOrderForm(request.POST, leaders=self.leaders, entered=self.entered)
        if not form.is_valid():
            return self._render(_('Formulář se nepodařilo zpracovat, zkus to prosím znovu.'))
        data = form.cleaned_data
        kind = data['kind']
        if kind == EventPaymentOrder.Kind.SKIPPED:
            payment_orders.skip_order(self.event, request.user)
            messages.success(request, _('Platba se posílat nebude a IS ji nebude připomínat.'))
            return HttpResponseRedirect(reverse('events:payments'))

        filled = {key: data[key] for key in ('note', 'kind', 'leaders', 'entered')}
        if data['seen'] != self.seen:
            return self._render(_('Od otevření stránky se částka změnila, nebo už platbu někdo odeslal. Zkontroluj ji prosím znovu.'), **filled)
        if not self.to_pay or not settings.EVENT_PAYMENT_TREASURER_EMAILS:
            return self._render(_('Tuhle platbu teď nejde odeslat.'), **filled)

        people = {
            EventPaymentOrder.Kind.LEADER: [account for account in self.leaders if account.pk in data['leaders']],
            EventPaymentOrder.Kind.ENTERED: [account for account in self.entered if account.pk in data['entered']],
        }.get(kind, [])
        try:
            payment_orders.send_order(self.debt, self.event, request.user, data['note'], kind, people)
        except OSError:  # includes the errors of SMTP
            logger.exception(f'Cannot send the payment order of event {self.event}')
            return self._render(_('E-mail se nepodařilo odeslat, zkus to prosím za chvíli znovu.'), **filled)
        messages.success(request, _('E-mail s platbou je odeslaný.'))
        return HttpResponseRedirect(reverse('events:payments'))


class EventPaymentDetails(View):
    """The treasurer opens this from the e-mail, without a login, and sees the amount valid now."""

    def get(self, request, token):
        try:
            pk = payment_orders.SIGNER.unsign(token)
        except signing.BadSignature:
            raise Http404()
        event = get_object_or_404(Event, pk=pk, handled=True)
        is_fresh = event.cancelled or payment_orders.refresh_balance(event, max_age=timedelta(minutes=2))
        debt = None if event.cancelled else payment_orders.get_debt(event)
        return render(request, 'event/payment_details.html', {
            'event': event, 'debt': debt, 'is_fresh': is_fresh, 'club_id': settings.CLUB_ID,
        })
