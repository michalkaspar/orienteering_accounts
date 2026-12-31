"""
Payments of the club to the organizers of the races.

What the club owes is known by ORIS, what it has sent is in the outgoing bank transactions. ORIS also knows which
payments the organizer has confirmed, for races in a foreign currency it is the only source.
"""
import logging
import re
import typing
import urllib.parse
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

import requests
from django.conf import settings
from django.db.models import F, Q, QuerySet, Sum
from django.utils import timezone
from django.utils.translation import gettext as _

from orienteering_accounts.account.models import BankTransaction
from orienteering_accounts.entry.models import Entry
from orienteering_accounts.event.models import Event, EventPayment, EventPaymentOrder
from orienteering_accounts.oris.client import ORISClient, ORISRateLimitExceeded

logger = logging.getLogger(__name__)

ZERO = Decimal(0)

# The payment is sent after the entries are closed, sometimes only after the race
DAYS_BEFORE_RACE, DAYS_AFTER_RACE = 90, 120


# ---------- What the club owes ----------

def update_balances():
    now, today = timezone.now(), timezone.localdate()
    events = Event.objects.filter(
        Q(balance_synced_at__isnull=True, date__gte=today - timedelta(days=settings.ORIS_BALANCE_HISTORY_DAYS))
        | Q(
            balance_synced_at__lt=now - timedelta(hours=settings.ORIS_BALANCE_REFRESH_HOURS),
            date__gte=today - timedelta(days=settings.ORIS_BALANCE_REFRESH_DAYS_AFTER),
        ),
        handled=True, cancelled=False, entry_date_1__lte=now,
    ).order_by(F('balance_synced_at').asc(nulls_first=True), '-date')

    for event in events[:settings.ORIS_BALANCE_EVENTS_PER_RUN]:
        try:
            _update_balance(event)
        except (requests.ConnectionError, requests.Timeout, requests.HTTPError, ORISRateLimitExceeded):
            logger.warning('ORIS does not answer, the balances will be downloaded in the next run', exc_info=True)
            return
        except Exception:
            # Try it again tomorrow, the other races must not wait for this one
            logger.exception(f'Cannot download the balance of event {event}')
            Event.objects.filter(pk=event.pk).update(balance_synced_at=now)


def _update_balance(event: Event):
    if event.balance_synced_at is None:
        # Old races are not imported any more, so they do not know with which others they are billed
        event.oris_multi_parent_id = ORISClient.get_event(event.oris_id).oris_multi_parent_id or None
        event.save(update_fields=['oris_multi_parent_id'])
    event.store_balance(ORISClient.get_club_event_balance(event.oris_id))


# ---------- Debts: a race, or more races that ORIS bills together ----------

@dataclass
class Debt:
    events: typing.List[Event]
    payments: typing.List[EventPayment]
    orders: typing.List[EventPaymentOrder] = field(default_factory=list)  # the newest first

    class State:
        PAID, CONFIRMED, DIFFERENT, UNPAID = 'paid', 'confirmed', 'different', 'unpaid'

    @property
    def event(self) -> Event:
        """The payments are kept at this one."""
        return self.events[0]

    @property
    def _balance_event(self) -> Event:
        return max(self.events, key=lambda event: event.balance_synced_at)

    @property
    def total(self) -> Decimal:
        return self._balance_event.balance_total

    @property
    def confirmed(self) -> Decimal:
        return self._balance_event.balance_paid

    @property
    def variable_symbol(self) -> str:
        return self._balance_event.balance_vs

    @property
    def currency(self) -> str:
        return self.event.currency if self.event.is_in_foreign_currency else 'Kč'

    @property
    def event_currency(self) -> str:
        return self.event.currency

    @property
    def sent(self) -> Decimal:
        return sum((payment.amount for payment in self.payments), ZERO)

    @property
    def missing(self) -> Decimal:
        return self.total - self.sent

    @property
    def overpaid(self) -> Decimal:
        return -self.missing

    @property
    def to_pay(self) -> Decimal:
        """What is left to send, the organizer may have confirmed even a payment that is not in the bank here."""
        return ZERO if self.is_solved else max(self.total - max(self.sent, self.confirmed), ZERO)

    @property
    def synced_at(self):
        return self._balance_event.balance_synced_at

    @property
    def message(self) -> str:
        return f'TZL {self.event.name}'[:60]

    @property
    def qr_url(self) -> typing.Optional[str]:
        """The same generator as for the payments of the members. None if the account is not a Czech one."""
        account = split_account(self.event.entry_bank_account)
        if not account or self.event.is_in_foreign_currency or not self.to_pay:
            return None
        prefix, number, bank_code = account
        params = {
            'accountNumber': number, 'bankCode': bank_code, 'amount': f'{self.to_pay:.2f}', 'currency': 'CZK',
            'message': self.message, 'size': 200,
        }
        if prefix:
            params['accountPrefix'] = prefix
        if re.fullmatch(r'\d{1,10}', self.variable_symbol.strip()):
            params['vs'] = self.variable_symbol.strip()
        return f'https://api.paylibo.com/paylibo/generator/czech/image?{urllib.parse.urlencode(params)}'

    @property
    def state(self) -> str:
        if self.payments and self.missing == 0:
            return self.State.PAID
        if self.missing >= 0 and self.confirmed >= self.total:
            return self.State.CONFIRMED  # the organizer does not want more
        return self.State.DIFFERENT if self.payments else self.State.UNPAID

    @property
    def is_solved(self) -> bool:
        return self.state in (self.State.PAID, self.State.CONFIRMED)

    @property
    def state_label(self) -> str:
        return {
            self.State.PAID: _('Zaplaceno'),
            self.State.CONFIRMED: _('Potvrzeno v ORISu'),
            self.State.DIFFERENT: _('Nesedí částka'),
            self.State.UNPAID: _('Nezaplaceno'),
        }[self.state]


def get_debts(events: QuerySet) -> typing.List[Debt]:
    """The races billed together are returned whole, even when only one of them is among the events."""
    events = events.filter(balance_synced_at__isnull=False, handled=True, cancelled=False)
    ids = {event.billed_together_id for event in events}
    groups = defaultdict(list)
    for event in Event.objects.filter(
        Q(oris_id__in=ids) | Q(oris_multi_parent_id__in=ids),
        balance_synced_at__isnull=False, handled=True, cancelled=False,
    ).order_by('date', 'pk'):
        groups[event.billed_together_id].append(event)

    payments = defaultdict(list)
    for payment in EventPayment.objects.filter(
        event__in=[event.pk for group in groups.values() for event in group], is_removed=False
    ).select_related('bank_transaction'):
        payments[payment.event_id].append(payment)

    orders = defaultdict(list)
    for order in EventPaymentOrder.objects.filter(
        event__in=[event.pk for group in groups.values() for event in group]
    ).select_related('sent_by', 'event'):
        orders[order.event.billed_together_id].append(order)

    debts = [
        Debt(group, [payment for event in group for payment in payments[event.pk]], orders[group_id])
        for group_id, group in groups.items()
    ]
    return sorted(
        (debt for debt in debts if debt.total or debt.payments), key=lambda debt: (debt.event.date, debt.event.pk), reverse=True
    )


# ---------- Matching with the bank ----------

def get_fees_billed_together(event: Event) -> typing.Optional[Decimal]:
    """
    Entry fees of the other races of the weekend, ORIS gives one balance for all of them.
    None if there is a relay, ORIS gives the fee of the whole team there.
    """
    others = Entry.objects.filter(event__in=event.billed_together.exclude(pk=event.pk)).select_related('event')
    if any(entry.event.is_relay for entry in others):
        return None
    return sum((entry.fee + entry.additional_services_cost_sum for entry in others), ZERO)


def get_outgoing_transactions(event: Event) -> QuerySet:
    return BankTransaction.objects.filter(
        amount__lt=0,
        date__date__gte=event.date - timedelta(days=DAYS_BEFORE_RACE),
        date__date__lte=event.date + timedelta(days=DAYS_AFTER_RACE),
    )


def get_free_amounts(transactions: typing.Iterable[BankTransaction]) -> typing.Dict[int, Decimal]:
    """What is left of the outgoing transactions after the races already paid by them."""
    used = dict(
        EventPayment.objects.filter(bank_transaction__in=[t.pk for t in transactions], is_removed=False)
        .values_list('bank_transaction').annotate(Sum('amount')).order_by()
    )
    return {transaction.pk: -transaction.amount - used.get(transaction.pk, ZERO) for transaction in transactions}


def normalize_symbol(symbol: typing.Optional[str]) -> str:
    symbol = (symbol or '').strip().lstrip('0')
    return symbol if symbol.isdigit() else ''  # organizers also write e.g. "xxxx1013"


def split_account(text: typing.Optional[str]) -> typing.Optional[typing.Tuple[str, str, str]]:
    """Prefix, number and code of the bank. None unless there is exactly one account in the text of the organizer."""
    accounts = re.findall(r'(?<![\d-])(?:(\d{1,6})\s*-\s*)?(\d{2,10})\s*/\s*(\d{4})(?!\d)', text or '')
    return accounts[0] if len(accounts) == 1 else None


def normalize_account(text: typing.Optional[str]) -> typing.Optional[typing.Tuple[str, str]]:
    """Number and code of the bank, without the prefix, which the import does not have."""
    match = re.search(r'(\d{2,10})\s*/\s*(\d{4})(?!\d)', text or '')
    return (match.group(1).lstrip('0'), match.group(2)) if match else None


def _get_counterparty_account(transaction: BankTransaction) -> typing.Optional[typing.Tuple[str, str]]:
    counterparty = transaction.counterparty
    number = ((counterparty.get('account') or {}).get('accountNumber') or '').split('-')[-1]
    bank_code = (counterparty.get('organisationIdentification') or {}).get('bankCode') or ''
    return normalize_account(f'{number}/{bank_code}')


def _is_payment_of(transaction: BankTransaction, debt: Debt) -> bool:
    """
    Two of three things have to agree: symbol, account and amount. The symbol alone is not enough,
    many organizers want only the number of the club.
    """
    symbol, account = normalize_symbol(debt.variable_symbol), normalize_account(debt.event.entry_bank_account)
    return sum((
        bool(symbol) and normalize_symbol(transaction.variable_symbol) == symbol,
        account is not None and _get_counterparty_account(transaction) == account,
        -transaction.amount == debt.missing,
    )) >= 2


def match_payments():
    """Only what is certain is matched: the transaction fits a single race. The rest is assigned by hand."""
    today = timezone.localdate()
    debts = [
        debt for debt in get_debts(Event.objects.filter(date__gte=today - timedelta(days=settings.ORIS_BALANCE_HISTORY_DAYS)))
        if debt.missing > 0 and not debt.event.is_in_foreign_currency
    ]
    if not debts:
        return

    transactions = BankTransaction.objects.filter(
        amount__lt=0, event_payments__isnull=True,
        date__date__gte=min(debt.event.date for debt in debts) - timedelta(days=DAYS_BEFORE_RACE),
    ).order_by('date')
    for transaction in transactions:
        day = timezone.localtime(transaction.date).date()
        fitting = [
            debt for debt in debts
            if debt.missing > 0
            and debt.event.date - timedelta(days=DAYS_BEFORE_RACE) <= day <= debt.event.date + timedelta(days=DAYS_AFTER_RACE)
            and _is_payment_of(transaction, debt)
        ]
        exact = [debt for debt in fitting if debt.missing == -transaction.amount]
        fitting = exact or fitting
        if len(fitting) != 1:
            continue
        debt = fitting[0]
        debt.payments.append(EventPayment.objects.create(
            event=debt.event, bank_transaction=transaction, amount=-transaction.amount
        ))
        logger.info(f'Bank transaction {transaction.pk} is a payment for event {debt.event}')
