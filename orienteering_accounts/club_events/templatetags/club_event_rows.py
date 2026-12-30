import typing

from django import template
from django.utils import timezone

from orienteering_accounts.account.models import Account, Transaction
from orienteering_accounts.club_events.models import Signup

register = template.Library()


@register.simple_tag
def account_rows(transactions: typing.List[Transaction], account: Account, this_year: bool) -> list:
    """
    Transactions together with the entries for club events, the newest first. An entry that has already been charged
    is only named in its transaction. An event of this year or later stays among the current ones.
    """
    year = timezone.localdate().year
    charged = {}
    rows = list(transactions)
    for signup in account.signups.select_related('club_event__race', 'charge').prefetch_related('club_event__questions'):
        if signup.charge_id:
            charged[signup.charge_id] = signup
        elif this_year == (max(signup.club_event.starts_on.year, timezone.localtime(signup.created).year) >= year):
            rows.append(signup)
    for transaction in transactions:
        transaction.signup = charged.get(transaction.pk)
    return sorted(rows, key=lambda row: row.created, reverse=True)
