from datetime import datetime, timezone
from decimal import Decimal
from unittest import mock

from django.test import TestCase
from django.urls import reverse
from freezegun import freeze_time
from model_bakery import baker

from orienteering_accounts.account import models
from orienteering_accounts.account.models import Account, BankTransaction, PaymentPeriod, Permission, Role, Transaction


@freeze_time('2027-04-10 12:00:00')
class AssignBankTransactionTestCase(TestCase):

    def setUp(self):
        patcher = mock.patch.object(models, 'google_client')
        self.google = patcher.start()
        self.addCleanup(patcher.stop)
        self.admin = baker.make(Account, is_superuser=True, first_name='Eva', last_name='Správná')
        self.client.force_login(self.admin)
        self.child = baker.make(
            Account, registration_number='TZL1601', born_year=16, email='a@example.cz',
            is_active=False, removed_from_google_workspace=True,
        )
        self.payment = self._payment()
        self.url = reverse('accounts:bank_transaction_assign', args=[self.payment.pk])

    def _payment(self, amount=5500, **kwargs):
        return baker.make(
            BankTransaction, account=None, amount=Decimal(amount), charged=False, transaction_data={},
            purpose=BankTransaction.BankTransactionPurpose.UNKNOWN, sender_name='Jan Nový',
            date=datetime(2027, 4, 9, 10, tzinfo=timezone.utc), **kwargs
        )

    def _assign(self, **data):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.url, {'account': self.child.pk, 'purpose': 'CLUB_MEMBERSHIP', **data})

    def test_membership_payment(self):
        self.assertContains(self.client.get(self.url), 'Jan Nový')
        self.assertRedirects(self._assign(), reverse('accounts:detail', args=[self.child.pk]))

        self.payment.refresh_from_db()
        self.child.refresh_from_db()
        transaction = self.child.transactions.get()
        self.assertEqual((self.payment.account, self.payment.charged), (self.child, True))
        self.assertEqual((transaction.amount, transaction.author_name), (Decimal(5500), 'Eva Správná'))
        self.assertEqual((transaction.period.year, transaction.period.kind), (2027, PaymentPeriod.Kind.FULL))
        self.assertEqual(transaction.origin_bank_transaction, self.payment)
        self.assertTrue(self.child.is_active)
        self.google.add_member.assert_called_once()

    def test_half_is_recognized_and_chosen_period_wins(self):
        BankTransaction.objects.update(amount=2750)
        self._assign()
        self.assertEqual(self.child.transactions.get().period.kind, PaymentPeriod.Kind.FIRST_HALF)

        self.url = reverse('accounts:bank_transaction_assign', args=[self._payment().pk])
        period = baker.make(PaymentPeriod)
        self._assign(period=period.pk)
        self.assertTrue(self.child.transactions.filter(period=period).exists())

    def test_credit_for_races(self):
        self._assign(purpose='DEBTS')
        transaction = self.child.transactions.get()
        self.assertEqual((transaction.purpose, transaction.period), (Transaction.TransactionPurpose.DEBTS, None))
        self.child.refresh_from_db()
        self.assertFalse(self.child.is_active)

    def test_year_without_a_period_asks_for_it(self):
        BankTransaction.objects.update(date=datetime(2025, 4, 9, tzinfo=timezone.utc))
        self.assertContains(self._assign(), 'vyberte ho ručně')
        self.assertFalse(Transaction.objects.exists())

    def test_payment_cannot_be_assigned_twice(self):
        self._assign()
        self.assertEqual(self._assign().status_code, 404)
        self.assertEqual(Transaction.objects.count(), 1)

    def test_outgoing_payment_cannot_be_assigned(self):
        BankTransaction.objects.update(amount=-100)
        self.assertEqual(self._assign().status_code, 404)

    def test_deleted_transaction_returns_the_payment_among_unassigned(self):
        self._assign()
        self.child.transactions.get().delete()
        self.payment.refresh_from_db()
        self.assertTrue(self.payment.is_assignable)
        self.assertFalse(self.payment.charged)

    def test_list_offers_only_what_can_be_assigned(self):
        self._payment(amount=-50)
        url = reverse('accounts:all_bank_transactions')
        self.assertContains(self.client.get(url), 'Přiřadit členovi', count=1)
        self.assertEqual(len(self.client.get(url, {'unassigned': 1}).context['object_list']), 1)

    def test_permission_to_view_payments_is_not_enough(self):
        role = baker.make(Role)
        role.permissions.add(baker.make(Permission, code='view_all_bank_transactions'))
        self.client.force_login(baker.make(Account, role=role))
        self.assertEqual(self._assign().status_code, 403)
        self.assertNotContains(self.client.get(reverse('accounts:all_bank_transactions')), 'Přiřadit členovi')

        role.permissions.add(baker.make(Permission, code='add_transaction'))
        self.assertEqual(self._assign().status_code, 302)
