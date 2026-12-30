"""Compares the club membership in ORIS with the registrations in sections and with the payments in the IS."""

import typing
from dataclasses import dataclass, field
from datetime import date

from django.conf import settings

from orienteering_accounts.account.models import Account
from orienteering_accounts.oris import choices as oris_choices
from orienteering_accounts.oris.client import ORISClient
from orienteering_accounts.oris.models import ClubMember

SECTIONS = (oris_choices.SPORT_OB, oris_choices.SPORT_MTBO, oris_choices.SPORT_LOB, oris_choices.SPORT_TRAIL)


class MembershipCheckUnavailable(Exception):
    """ORIS returned no data. An empty answer would put the whole club on the list."""


@dataclass
class CheckedMember:
    member: ClubMember
    account: typing.Optional[Account]


@dataclass
class MembershipCheck:
    year: int
    unregistered: typing.List[CheckedMember] = field(default_factory=list)
    unpaid: typing.List[CheckedMember] = field(default_factory=list)
    archived: typing.List[CheckedMember] = field(default_factory=list)

    @property
    def has_findings(self) -> bool:
        return bool(self.unregistered or self.unpaid or self.archived)


def get_membership_check(today: date = None) -> MembershipCheck:
    today = today or date.today()

    members = [member for member in ORISClient.get_club_members().values() if member.is_valid_on(today)]
    registered = {
        user.oris_id
        for sport in SECTIONS
        for user in ORISClient.get_registered_users(year=today.year, sport=sport, club_id=settings.CLUB_ID)
    }
    if not members or not registered:
        raise MembershipCheckUnavailable('ORIS returned no club members or no registrations')

    accounts = {account.oris_id: account for account in Account.all_objects.all()}
    check = MembershipCheck(year=today.year)

    for member in sorted(members, key=lambda m: (m.last_name, m.first_name)):
        account = accounts.get(member.user_id)
        checked = CheckedMember(member=member, account=account)

        if account and not account.is_active:
            check.archived.append(checked)
            continue
        if member.user_id not in registered and not (account and account.is_member_without_registration):
            check.unregistered.append(checked)
        if not account or not account.club_membership_paid:
            check.unpaid.append(checked)

    return check
