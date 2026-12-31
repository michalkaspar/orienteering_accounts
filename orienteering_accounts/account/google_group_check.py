"""Compares the addresses in the Google group of the members with the accounts in the IS. Changes nothing."""

import typing
from dataclasses import dataclass, field

from orienteering_accounts.account.models import Account
from orienteering_accounts.google.client import client as google_client


class GoogleGroupCheckUnavailable(Exception):
    """Google returned nobody. An empty answer would put the whole club on the list."""


@dataclass
class CheckedAddress:
    email: str
    accounts: typing.List[Account]


@dataclass
class GoogleGroupCheck:
    missing: typing.List[CheckedAddress] = field(default_factory=list)  # should be in the group
    extra: typing.List[CheckedAddress] = field(default_factory=list)  # no member with this address should be there

    @property
    def has_findings(self) -> bool:
        return bool(self.missing or self.extra)

    @property
    def fingerprint(self) -> typing.List[typing.List[str]]:
        return [[address.email for address in addresses] for addresses in (self.missing, self.extra)]


def get_google_group_check() -> GoogleGroupCheck:
    in_group = {member['email'].strip().lower() for member in google_client.get_group_members() if member.get('email')}
    if not in_group:
        raise GoogleGroupCheckUnavailable('Google returned no members of the group')

    accounts_by_email, expected = {}, set()
    for account in Account.all_objects.order_by('last_name', 'first_name'):
        for email in {email.strip().lower() for email in account.email_recipients if email}:
            accounts_by_email.setdefault(email, []).append(account)
            if account.is_active and not account.removed_from_google_workspace:
                expected.add(email)

    def check(emails):
        return [CheckedAddress(email, accounts_by_email.get(email, [])) for email in sorted(emails)]

    return GoogleGroupCheck(missing=check(expected - in_group), extra=check(in_group - expected))
