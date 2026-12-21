from datetime import date, timedelta
from types import SimpleNamespace
from unittest import mock

from django.core.management import call_command
from django.test import TestCase
from model_bakery import baker

from orienteering_accounts.account import models, services
from orienteering_accounts.account.models import Account, BankTransaction


class BankOutageTestCase(TestCase):

    def setUp(self):
        self.period = baker.make('account.PaymentPeriod', date_from=date.today(), date_to=date.today() + timedelta(days=60))
        self.account = baker.make(
            Account, registration_number='TZL0001', email='a@x.cz', is_active=False, removed_from_google_workspace=True
        )
        patcher = mock.patch.object(models, 'google_client')
        self.google = patcher.start()
        self.addCleanup(patcher.stop)

    def _pay(self, registered=None):
        payment = mock.Mock(
            entryReference='TX1', variable_symbol=f'{date.today().year}0001', valueDate='2026-02-06T10:00:00+01:00',
            amount=SimpleNamespace(value=5000.0), dict=lambda: {},
            entryDetails=SimpleNamespace(transactionDetails=SimpleNamespace(
                relatedParties=SimpleNamespace(counterParty=None), remittanceInformation=None
            )),
        )
        with mock.patch.object(services, '_get_oris_registered_numbers', return_value=registered or set()), \
                self.captureOnCommitCallbacks(execute=True):
            services.process_bank_transactions_batch([payment], self.period)
        self.account.refresh_from_db()

    def _assert_paid(self):
        self.assertEqual((BankTransaction.objects.count(), self.account.transactions.count()), (1, 1))
        self.assertTrue(self.account.is_active and self.account.club_membership_paid)

    def test_payment_returns_the_member_to_the_group(self):
        self._pay()
        self._assert_paid()
        self.google.add_member.assert_called_once()
        self.assertFalse(self.account.removed_from_google_workspace)

    def test_google_outage_keeps_the_payment_and_is_retried(self):
        self.google.add_member.side_effect = OSError('Google is down')
        with self.assertLogs(level='ERROR'):
            self._pay()
        self._assert_paid()
        self.assertTrue(self.account.removed_from_google_workspace)

        self.google.add_member.side_effect = None
        call_command('remove_from_googlespace')
        self.account.refresh_from_db()
        self.assertFalse(self.account.removed_from_google_workspace)
        self.google.delete_member.assert_not_called()

    def test_mail_outage_keeps_the_payment(self):
        with mock.patch.object(models.email_utils, 'send_email', side_effect=OSError), self.assertLogs(level='ERROR'):
            self._pay(registered={'TZL9999'})
        self._assert_paid()

    def test_repeated_import_calls_nothing_again(self):
        self._pay()
        self._pay()
        self._assert_paid()
        self.google.add_member.assert_called_once()

    def test_unpaid_member_is_not_returned(self):
        Account.all_objects.update(is_active=True)
        call_command('remove_from_googlespace')
        self.google.add_member.assert_not_called()
