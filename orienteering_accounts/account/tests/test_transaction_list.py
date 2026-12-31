from datetime import datetime, timezone
from decimal import Decimal
from unittest import mock

from django.test import TestCase
from django.urls import reverse
from freezegun import freeze_time
from model_bakery import baker

from orienteering_accounts.account.models import Account, Transaction

Purpose = Transaction.TransactionPurpose


@mock.patch('orienteering_accounts.account.signals.check_balance')
class TransactionListTestCase(TestCase):

    def setUp(self):
        self.account = baker.make(
            Account, registration_number='TZL8001', first_name='Jan', last_name='Novák', init_balance=0, is_active=True)
        self.entry = baker.make(
            'entry.Entry', account=self.account, event=baker.make('event.Event', name='Vánoční závod'), additional_services=[])

    def _transaction(self, purpose, amount, year, note=''):
        transaction = baker.make(
            Transaction, account=self.account, origin_entry=self.entry, purpose=purpose, amount=Decimal(amount), note=note)
        Transaction.objects.filter(pk=transaction.pk).update(created=datetime(year, 6, 1, tzinfo=timezone.utc))
        return transaction

    @staticmethod
    def _shown(transactions):
        return sum(t.total_with_others if t.is_entry and t.other_debts else t.amount for t in transactions)

    def test_costs_charged_in_another_year_than_the_entry(self, _check_balance):
        self._transaction(Purpose.ENTRY, -100, 2026)
        self._transaction(Purpose.ENTRY_OTHER, -30, 2026, 'Oběd')
        bus = self._transaction(Purpose.ENTRY_OTHER, -500, 2027, 'Autobus')
        with freeze_time('2027-02-01'):
            this_year = self.account.get_transactions_descendant_this_year()
            history = self.account.get_transactions_descendant_other()
            self.assertEqual(this_year, [bus])
            self.assertEqual(self._shown(this_year), -500)
            self.assertEqual(self._shown(history), -130)
            self.assertEqual(self._shown(this_year) + self._shown(history), self.account.balance)
            response = self.client.get(reverse('accounts:transactions', args=[self.account.key]))
        self.assertContains(response, 'Autobus')
        self.assertContains(response, 'Vánoční závod', 2)

    def test_costs_of_the_same_year_stay_inside_the_entry(self, _check_balance):
        entry_fee = self._transaction(Purpose.ENTRY, -100, 2027)
        self._transaction(Purpose.ENTRY_OTHER, -500, 2027, 'Autobus')
        with freeze_time('2027-02-01'):
            transactions = self.account.get_transactions_descendant_this_year()
        self.assertEqual(transactions, [entry_fee])
        self.assertEqual(self._shown(transactions), -600)

    def test_transaction_of_an_archived_member(self, _check_balance):
        Account.objects.filter(pk=self.account.pk).update(is_active=False)
        self.client.force_login(baker.make(Account, registration_number='TZL9999', is_superuser=True, is_active=True))
        url = reverse('accounts:transaction_add', args=[self.account.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.post(url, {
            'account': self.account.pk, 'transaction_type': 'COST', 'amount': '250', 'purpose': Purpose.OTHER, 'note': 'Vráceno',
        })
        self.assertRedirects(response, reverse('accounts:detail', args=[self.account.pk]))
        self.assertEqual(self.account.transactions.get().amount, -250)

    def test_qr_code_has_an_amount_only_with_a_debt(self, _check_balance):
        self._transaction(Purpose.DEBTS, 300, 2027)
        self.assertNotIn('amount=', self.account.debts_payment_qr_url)
        self._transaction(Purpose.OTHER, -450, 2027)
        self.assertIn('amount=150', Account.objects.get(pk=self.account.pk).debts_payment_qr_url)
