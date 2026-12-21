from datetime import date, timedelta
from unittest import mock

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.account import models
from orienteering_accounts.account.models import Account


class FakeGroup:
    def __init__(self, *emails):
        self.emails = {email.lower() for email in emails}

    def add_member(self, email, group_email):
        self.emails.add(email.lower())

    def delete_member(self, email, group_email):
        self.emails.discard(email.lower())


class GoogleGroupTestCase(TestCase):

    def _group(self, *emails):
        group = FakeGroup(*emails)
        patcher = mock.patch.object(models, 'google_client', group)
        patcher.start()
        self.addCleanup(patcher.stop)
        return group

    def _account(self, number, email, email2='', **kwargs):
        return baker.make(
            Account, registration_number=f'TZL{number}', email=email, email2=email2, is_active=True,
            role=baker.make('account.Role'), **kwargs
        )

    def _edit(self, account, **changes):
        self.client.force_login(baker.make(Account, registration_number='TZL9999', is_superuser=True, is_active=True, email='s@x.cz'))
        data = {'role': account.role.pk, 'email': account.email, 'email2': account.email2, 'is_active': 'on', 'clubroom_chip_number': '', **changes}
        response = self.client.post(
            reverse('accounts:edit', args=[account.pk]), {key: value for key, value in data.items() if value is not None}
        )
        self.assertEqual(response.status_code, 302)
        account.refresh_from_db()

    def test_removing_the_second_email_keeps_the_first(self):
        group = self._group('a@x.cz', 'b@x.cz')
        account = self._account('0001', 'a@x.cz', 'b@x.cz')
        self._edit(account, email2='')
        self.assertEqual(group.emails, {'a@x.cz'})
        self.assertFalse(account.removed_from_google_workspace)

    def test_changing_an_email_replaces_only_that_one(self):
        group = self._group('a@x.cz', 'b@x.cz')
        self._edit(self._account('0001', 'a@x.cz', 'b@x.cz'), email='c@x.cz')
        self.assertEqual(group.emails, {'b@x.cz', 'c@x.cz'})

    def test_swapping_emails_keeps_both(self):
        group = self._group('a@x.cz', 'b@x.cz')
        self._edit(self._account('0001', 'a@x.cz', 'b@x.cz'), email='b@x.cz', email2='a@x.cz')
        self.assertEqual(group.emails, {'a@x.cz', 'b@x.cz'})

    def test_deactivation_removes_all_addresses(self):
        group = self._group('a@x.cz', 'b@x.cz')
        account = self._account('0001', 'a@x.cz', 'b@x.cz')
        self._edit(account, email='c@x.cz', is_active=None)
        self.assertEqual(group.emails, set())
        self.assertTrue(account.removed_from_google_workspace)

    def test_removed_member_is_not_added_by_an_edit(self):
        group = self._group()
        self._edit(self._account('0001', 'a@x.cz', removed_from_google_workspace=True), email='b@x.cz')
        self.assertEqual(group.emails, set())

    def test_family_address_stays_until_the_last_member_leaves(self):
        group = self._group('rodina@x.cz')
        child = self._account('0001', 'Rodina@x.cz')
        parent = self._account('0002', 'rodic@x.cz', 'rodina@x.cz')
        child.remove_from_google_workspace_group()
        self.assertEqual(group.emails, {'rodina@x.cz'})
        parent.remove_from_google_workspace_group()
        self.assertEqual(group.emails, set())

    def test_inactive_member_does_not_hold_the_address(self):
        group = self._group('rodina@x.cz')
        former = self._account('0001', 'rodina@x.cz')
        Account.objects.filter(pk=former.pk).update(is_active=False)
        self._account('0002', 'rodina@x.cz').remove_from_google_workspace_group()
        self.assertEqual(group.emails, set())

    def test_daily_cleanup_keeps_the_address_of_a_paying_sibling(self):
        group = self._group('rodina@x.cz')
        period = baker.make('account.PaymentPeriod', date_from=date.today(), date_to=date.today() + timedelta(days=60))
        paying, former = self._account('0001', 'rodina@x.cz'), self._account('0002', 'rodina@x.cz')
        with mock.patch.object(Account, 'add_entry_rights_in_oris'):
            paying.transactions.create(amount=2000, purpose='CLUB_MEMBERSHIP', period=period)
        call_command('remove_from_googlespace')
        former.refresh_from_db()
        self.assertEqual((group.emails, former.removed_from_google_workspace), ({'rodina@x.cz'}, True))
