"""
Order to pay a race: the administrators get an e-mail, check it on a page of the IS and send it to the treasurer.
"""
import logging
import typing
from datetime import timedelta
from decimal import Decimal

import requests
from django.conf import settings
from django.core import signing
from django.db import transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from orienteering_accounts.account.models import Account
from orienteering_accounts.core.utils import emails as email_utils
from orienteering_accounts.event.models import Event, EventPaymentOrder
from orienteering_accounts.event.payments import Debt, get_debts
from orienteering_accounts.oris.client import ORISClient, ORISRateLimitExceeded

logger = logging.getLogger(__name__)

SIGNER = signing.Signer(salt='event-payment')


# ---------- E-mails to the administrators ----------

def send_late_reviews():
    """Nothing was owed at the deadline, so no e-mail was sent, but somebody has entered since then."""
    for event in Event.objects.filter(
        is_payment_review_waiting=True, handled=True, cancelled=False, date__gte=timezone.localdate(),
        balance_synced_at__isnull=False,
    ):
        if event.balance_total > event.balance_paid:
            event.send_payment_info_email()


def send_review_reminders():
    if not settings.EVENT_PAYMENT_TREASURER_EMAILS:
        return
    now = timezone.now()
    limit = now - timedelta(days=settings.EVENT_PAYMENT_REMINDER_DAYS)
    for event in Event.objects.filter(
        payment_review_sent_at__lt=limit, handled=True, cancelled=False,
        date__gte=timezone.localdate() - timedelta(days=settings.EVENT_PAYMENT_REMINDER_DAYS_AFTER_RACE),
    ).exclude(payment_review_reminded_at__gte=limit):
        if not event.is_payment_review_pending:
            continue
        debt = get_debt(event)
        if debt and debt.to_pay:
            logger.info(f'Reminding the payment of event {event}')
            event.send_payment_review(debt.to_pay, debt.event_currency, debt.variable_symbol, is_reminder=True)
            # Not only this one, the races billed together have a single reminder
            event.billed_together.update(payment_review_reminded_at=now)


# ---------- What is to be paid ----------

def refresh_balance(event: Event, max_age: timedelta) -> bool:
    """False if ORIS does not answer, the last known amount is used then."""
    if event.balance_synced_at and event.balance_synced_at > timezone.now() - max_age:
        return True
    try:
        balance = ORISClient.get_club_event_balance(event.oris_id)
    except (requests.RequestException, ORISRateLimitExceeded):
        logger.warning(f'Cannot download the balance of event {event}', exc_info=True)
        return False
    if balance is None and event.balance_total:
        return False  # an error of ORIS looks like this too, do not say that nothing is to be paid
    event.store_balance(balance)
    return True


def get_debt(event: Event) -> typing.Optional[Debt]:
    return next(iter(get_debts(Event.objects.filter(pk=event.pk))), None)


# ---------- Order for the treasurer ----------

def get_treasurer_url(event: Event) -> str:
    """The page works without a login, only the one who got the link knows it."""
    return f'https://{settings.PROJECT_DOMAIN}{reverse("events:payment_details", args=[SIGNER.sign(event.pk)])}'


def get_leaders(event: Event) -> typing.List[Account]:
    return _with_email(Account.objects.filter(event__in=event.billed_together))


def get_entered(event: Event) -> typing.List[Account]:
    return _with_email(Account.objects.filter(
        entries__event__in=event.billed_together, entries__services_only=False
    ))


def get_default_kind(event: Event, sender: Account) -> str:
    """Who gets the copy unless the administrator chooses somebody else."""
    # Somebody else than the one who checks the payments, no matter which administrator has opened the page
    checkers = {email.lower() for email in [sender.email, *settings.EVENT_PAYMENT_EMAILS_SEND_TO] if email}
    if event.leader and not checkers.intersection(email.lower() for email in event.leader.email_recipients if email):
        return EventPaymentOrder.Kind.LEADER
    if (event.level or {}).get('oris_id') in settings.ORIS_LEVELS_NATIONAL:
        return EventPaymentOrder.Kind.TREASURER
    return EventPaymentOrder.Kind.ENTERED


def _with_email(accounts) -> typing.List[Account]:
    return [
        account for account in accounts.distinct().order_by('last_name', 'first_name', 'pk')
        if any(account.email_recipients) and not account.skip_emails
    ]


def render_order(debt: Debt, event: Event, note: str) -> str:
    return render_to_string('emails/event_payment_order.html', {
        'debt': debt, 'note': note, 'details_url': get_treasurer_url(event), 'club_id': settings.CLUB_ID,
    })


@transaction.atomic
def send_order(debt: Debt, event: Event, sender: Account, note: str, kind: str, people: typing.List[Account]) -> EventPaymentOrder:
    treasurer = settings.EVENT_PAYMENT_TREASURER_EMAILS
    used = {email.lower() for email in treasurer}
    copies = []
    for person in people:
        for email in filter(None, person.email_recipients):
            if email.lower() not in used:
                used.add(email.lower())
                copies.append(email)

    order = EventPaymentOrder.objects.create(
        event=event, sent_by=sender, kind=kind, amount=debt.to_pay, note=note, copies=', '.join(copies),
    )
    # The last step: if it fails, the order is not saved either
    email_utils.send_email(
        recipient_list=list(treasurer),
        subject=f'{debt.event.date.strftime("%d.%m.%Y")} {debt.event.name} - prosba o platbu',
        html_content=render_order(debt, event, note),
        cc_list=copies,
        reply_to=[sender.email] if sender.email else list(settings.EVENT_PAYMENT_EMAILS_SEND_TO),
    )
    return order


def skip_order(event: Event, sender: Account) -> EventPaymentOrder:
    return EventPaymentOrder.objects.create(event=event, sent_by=sender, kind=EventPaymentOrder.Kind.SKIPPED, amount=Decimal(0))
