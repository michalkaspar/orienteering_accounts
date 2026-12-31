from decimal import Decimal
from unittest import mock

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.account.models import Account, EntryRightsChange

Reason = EntryRightsChange.Reason
SET_RIGHTS = 'orienteering_accounts.oris.client.ORISClient.set_club_entry_rights'


class EntryRightsLogTestCase(TestCase):

    def setUp(self):
        self.account = baker.make(
            Account, registration_number='TZL8001', first_name='Jan', last_name='Novák', init_balance=0, is_active=True,
            email='jan@example.cz', email2='', oris_id=1, oris_club_member_id=2, licence='C',
        )

    def _changes(self):
        return list(EntryRightsChange.objects.values_list('can_entry_self', 'can_entry_other', 'reason', 'failed'))

    @mock.patch(SET_RIGHTS, return_value=True)
    def test_debt_and_its_payment(self, _set_rights):
        with self.captureOnCommitCallbacks(execute=True):
            self.account.transactions.create(amount=Decimal(-100000), purpose='DLUHY')
        with self.captureOnCommitCallbacks(execute=True):
            self.account.transactions.create(amount=Decimal(100000), purpose='DLUHY')
        self.assertEqual(self._changes(), [(True, True, Reason.DEBT_PAID, False), (False, True, Reason.DEBT, False)])

    @mock.patch(SET_RIGHTS, return_value=False)
    def test_membership_not_paid(self, _set_rights):
        call_command('remove_entry_rights_in_oris')
        self.assertEqual(self._changes(), [(False, False, Reason.MEMBERSHIP, False)])

    @mock.patch(SET_RIGHTS, side_effect=OSError)
    def test_outage_of_oris_is_recorded(self, _set_rights):
        with self.assertRaises(OSError):
            self.account.remove_entry_rights_in_oris(Reason.DEBT)
        self.assertEqual(self._changes(), [(False, None, Reason.DEBT, True)])

    def test_list(self):
        other = baker.make(Account, registration_number='TZL8002', first_name='Eva', last_name='Jiná', is_active=False)
        baker.make(EntryRightsChange, account=self.account, can_entry_self=False, reason=Reason.DEBT)
        baker.make(EntryRightsChange, account=other, can_entry_self=True, reason=Reason.MEMBERSHIP_PAID)
        url = reverse('accounts:entry_rights_changes')
        self.client.force_login(self.account)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(baker.make(Account, registration_number='TZL9999', is_superuser=True, is_active=True))
        self.assertContains(self.client.get(url), 'Jiná Eva')
        response = self.client.get(url, {'account': self.account.pk})
        self.assertContains(response, 'Dluh překročil povolenou mez')
        self.assertNotContains(response, 'Jiná Eva')
        self.assertContains(self.client.get(reverse('accounts:detail', args=[self.account.pk])), f'{url}?account={self.account.pk}')
