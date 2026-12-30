from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from django.core import mail
from django.test import TestCase, override_settings
from freezegun import freeze_time
from model_bakery import baker

from orienteering_accounts.account.models import Account, BankTransaction, Transaction

ADULT, CHILD = 80, 15


@freeze_time('2026-02-06')
@override_settings(EVENT_PAYMENT_EMAILS_SEND_TO=['pokladna@example.com'])
class BankMatchingTestCase(TestCase):

    def setUp(self):
        self.period = baker.make('account.PaymentPeriod', date_from=date(2026, 1, 1), date_to=date(2026, 12, 31))
        patcher = mock.patch.object(Account, 'add_entry_rights_in_oris')
        self.add_rights = patcher.start()
        self.addCleanup(patcher.stop)

    def _account(self, number='1234', born_year=ADULT, **kwargs):
        return baker.make(
            Account, registration_number=f'TZL{number}', born_year=born_year, email='clen@example.com',
            is_active=True, oris_club_member_id=1, **kwargs
        )

    def _pay(self, variable_symbol, amount=2000, reference='TX1'):
        payment = mock.Mock(
            entryReference=reference, variable_symbol=variable_symbol, valueDate='2026-02-06T10:00:00+01:00',
            amount=SimpleNamespace(value=float(amount)), dict=lambda: {},
            entryDetails=SimpleNamespace(transactionDetails=SimpleNamespace(
                relatedParties=SimpleNamespace(counterParty=None), remittanceInformation=None
            )),
        )
        with self.captureOnCommitCallbacks(execute=True):
            Account.process_bank_transaction(payment, self.period)
        return BankTransaction.objects.get(remote_id=reference)

    def test_symbol_with_the_prefix_elsewhere_is_not_matched(self):
        self._account('1000')
        self._account('2026')
        for i, symbol in enumerate(('99991000', '30002026', '120261000', '2026100', '202610005', '2026 1000', 'x20261000')):
            self.assertIsNone(self._pay(symbol, reference=f'TX{i}').account, symbol)
        self.assertFalse(Transaction.objects.exists())

    def test_exact_symbols_are_matched(self):
        account = self._account()
        for i, symbol in enumerate(('20261234', '0020261234', ' 20251234 ', '10001234', '10011234')):
            self.assertEqual(self._pay(symbol, reference=f'TX{i}').account, account, symbol)

    def test_debt_symbol_of_a_number_that_looks_like_a_year(self):
        self._account('2026')
        self.assertEqual(self._pay('10002026').purpose, BankTransaction.BankTransactionPurpose.DEBTS)

    def test_full_payment_pays_the_membership(self):
        account = self._account()
        self._pay('20261234', 2000)
        self.assertTrue(account.club_membership_paid)
        self.assertEqual(mail.outbox, [])

    def test_partial_payment_is_recorded_and_reported(self):
        account = self._account(is_late_with_club_membership_payment=True)
        self._pay('20261234', 1)
        self.assertEqual(account.transactions.get().amount, Decimal(1))
        self.assertFalse(account.club_membership_paid)
        self.assertEqual(account.balance, Decimal(0) + account.init_balance)
        self.add_rights.assert_not_called()
        self.assertEqual([message.to for message in mail.outbox], [['pokladna@example.com']])

    def test_the_same_partial_payment_twice_counts_once(self):
        account = self._account()
        self._pay('20261234', 1000)
        self._pay('20261234', 1000)
        self.assertEqual(account.transactions.count(), 1)
        self.assertFalse(account.club_membership_paid)

    def test_payments_add_up(self):
        account = self._account(is_late_with_club_membership_payment=True)
        self._pay('20261234', 1500, 'TX1')
        self._pay('20261234', 500, 'TX2')
        self.assertTrue(account.club_membership_paid)
        self.assertFalse(account.transactions.filter(period=None).exists())
        self.assertTrue(self.add_rights.called)

    def test_child_may_pay_a_half(self):
        child = self._account(born_year=CHILD)
        self._pay('20261234', 2499, 'TX1')
        self.assertFalse(child.club_membership_paid)
        other = self._account('1235', CHILD)
        self._pay('20261235', 2500, 'TX2')
        self.assertTrue(other.club_membership_paid)

    def test_small_top_up_after_the_membership_is_paid(self):
        account = self._account()
        self._pay('20261234', 2000, 'TX1')
        self._pay('20261234', 100, 'TX2')
        self.assertFalse(account.transactions.filter(period=None).exists())
        self.assertEqual(mail.outbox, [])

    def test_treasurer_confirms_a_lower_amount_by_choosing_the_period(self):
        account = self._account(is_late_with_club_membership_payment=True)
        self._pay('20261234', 1800)
        payment = account.transactions.get()
        payment.period = self.period
        with self.captureOnCommitCallbacks(execute=True):
            payment.save()
        self.assertTrue(account.club_membership_paid)
        self.add_rights.assert_called_once()

    def test_email_failure_keeps_the_payment(self):
        account = self._account()
        with mock.patch('orienteering_accounts.account.models.email_utils.send_email', side_effect=OSError), \
                self.assertLogs(level='ERROR'):
            self._pay('20261234', 1)
        self.assertEqual(account.transactions.count(), 1)
