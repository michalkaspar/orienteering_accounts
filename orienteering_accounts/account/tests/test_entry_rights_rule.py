from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.account.models import Account, Transaction

Purpose = Transaction.TransactionPurpose


class EntryRightsRuleTestCase(TestCase):
    """Rights in ORIS come back only when the membership is paid and the debt is below the limit."""

    def setUp(self):
        for name in ('add_entry_rights_in_oris', 'remove_entry_rights_in_oris', 'send_entry_rights_restored_info_email',
                     'send_entry_rights_removed_info_email', 'send_debts_payment_info_email'):
            patcher = mock.patch.object(Account, name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

        today = date.today()
        self.period = baker.make('account.PaymentPeriod', date_from=today, date_to=today + timedelta(days=60))
        self.old_period = baker.make(
            'account.PaymentPeriod', date_from=today - timedelta(days=400), date_to=today - timedelta(days=1)
        )

    def _account(self, late, balance=0):
        return baker.make(
            Account, registration_number='TZL0001', is_late_with_club_membership_payment=late,
            init_balance=Decimal(balance), oris_club_member_id=1, is_active=True,
        )

    def _pay(self, account, amount, purpose=Purpose.DEBTS, period=None):
        with self.captureOnCommitCallbacks(execute=True):
            account.transactions.create(amount=Decimal(amount), purpose=purpose, period=period)
        account.refresh_from_db()

    def test_paid_debt_is_not_enough_without_membership(self):
        account = self._account(late=True, balance=-3000)
        self._pay(account, 3000)
        self.add_entry_rights_in_oris.assert_not_called()
        self.assertTrue(account.is_late_with_club_membership_payment)

    def test_paid_membership_is_not_enough_with_debt(self):
        account = self._account(late=True, balance=-3000)
        self._pay(account, 2000, Purpose.CLUB_MEMBERSHIP, self.period)
        self.add_entry_rights_in_oris.assert_not_called()
        self.send_entry_rights_removed_info_email.assert_called_once()
        self.assertFalse(account.is_late_with_club_membership_payment)

    def test_rights_return_after_both_payments_in_any_order(self):
        payments = [(3000, Purpose.DEBTS, None), (2000, Purpose.CLUB_MEMBERSHIP, self.period)]
        for order in (payments, payments[::-1]):
            self.add_entry_rights_in_oris.reset_mock()
            account = self._account(late=True, balance=-3000)
            self._pay(account, *order[0])
            self.add_entry_rights_in_oris.assert_not_called()
            self._pay(account, *order[1])
            self.add_entry_rights_in_oris.assert_called_once()
            account.delete()

    def test_debt_alone_is_enough_before_the_membership_is_late(self):
        account = self._account(late=False, balance=-3000)
        self._pay(account, 3000)
        self.add_entry_rights_in_oris.assert_called_once()

    def test_balance_exactly_at_the_limit_stays_blocked(self):
        account = self._account(late=True, balance=-2000)
        self._pay(account, 2000, Purpose.CLUB_MEMBERSHIP, self.period)
        self.add_entry_rights_in_oris.assert_not_called()

    def test_payment_for_an_old_period_restores_nothing(self):
        account = self._account(late=True)
        self._pay(account, 2000, Purpose.CLUB_MEMBERSHIP, self.old_period)
        self.add_entry_rights_in_oris.assert_not_called()
        self.assertTrue(account.is_late_with_club_membership_payment)

    def test_credit_added_by_hand_restores_nothing(self):
        account = self._account(late=True)
        admin = baker.make(Account, registration_number='TZL9999', is_superuser=True, is_active=True)
        self.client.force_login(admin)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse('accounts:transaction_add', args=[account.pk]), {
                'transaction_type': 'INCOME', 'amount': '1', 'purpose': Purpose.DEBTS, 'note': '',
                'account': account.pk, 'period': '',
            })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(account.transactions.get().author_name, admin.full_name)
        self.add_entry_rights_in_oris.assert_not_called()

    def test_one_oris_failure_does_not_stop_the_others(self):
        accounts = [
            baker.make(Account, registration_number=f'TZL000{i}', is_active=True, email=None) for i in range(1, 4)
        ]
        self.remove_entry_rights_in_oris.side_effect = [None, OSError, None]
        call_command('remove_entry_rights_in_oris')
        late = Account.objects.filter(is_late_with_club_membership_payment=True).count()
        self.assertEqual((self.remove_entry_rights_in_oris.call_count, late), (len(accounts), 2))
