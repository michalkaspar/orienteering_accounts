from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.test import TestCase
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.account import choices
from orienteering_accounts.account.models import Account, BankTransaction, Permission, Role, Transaction, TransactionChange

Purpose = Transaction.TransactionPurpose
ChangeType = TransactionChange.ChangeType


class TransactionHistoryTestCase(TestCase):
    """A change or a cancellation made by hand must be possible to trace back."""

    def setUp(self):
        for name in ('add_entry_rights_in_oris', 'remove_entry_rights_in_oris', 'send_entry_rights_restored_info_email',
                     'send_entry_rights_removed_info_email', 'send_debts_payment_info_email'):
            patcher = mock.patch.object(Account, name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

        self.member = self._account('TZL0001', first_name='Jana', last_name='Vzorová', oris_club_member_id=1)
        self.admin = self._account('TZL9999', first_name='Petr', last_name='Pokladník', is_superuser=True)
        self.transaction = self.member.transactions.create(amount=Decimal(500), purpose=Purpose.DEBTS, note='hotově')
        self.client.force_login(self.admin)

    def _account(self, number, permissions=(), **kwargs):
        role = None
        if permissions:
            role = baker.make(Role)
            role.permissions.set([
                Permission.objects.get_or_create(code=code, defaults={'name': code})[0] for code in permissions
            ])
        return baker.make(Account, registration_number=number, is_active=True, init_balance=0, role=role, **kwargs)

    def _edit(self, **data):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse('accounts:transaction_edit', args=[self.transaction.pk]), {
                'transaction_type': 'INCOME', 'amount': '500', 'purpose': Purpose.DEBTS, 'period': '', 'note': 'hotově',
                **data,
            })

    def _cancel(self, transaction=None, reason='zadáno dvakrát'):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(
                reverse('accounts:transaction_delete', args=[(transaction or self.transaction).pk]), {'reason': reason})

    def test_cancelled_transaction_stays_in_the_history(self):
        number, created = self.transaction.pk, self.transaction.created
        self.assertRedirects(self._cancel(), reverse('accounts:detail', args=[self.member.pk]))

        self.assertEqual(self.member.balance, 0)
        change = self.member.transaction_changes.get()
        self.assertEqual(
            (change.change_type, change.transaction_number, change.transaction_created, change.amount_before),
            (ChangeType.CANCEL, number, created, Decimal(500)),
        )
        self.assertEqual((change.reason, change.author, change.author_name), ('zadáno dvakrát', self.admin, 'Petr Pokladník'))

    def test_member_sees_the_cancellation(self):
        self._cancel(reason='<b>omyl</b>')
        self.client.force_login(self.member)
        response = self.client.get(reverse('accounts:transactions', args=[self.member.key]))
        self.assertContains(response, 'Úpravy a storna')
        self.assertContains(response, '&lt;b&gt;omyl&lt;/b&gt;')
        self.assertContains(response, 'Petr Pokladník')
        self.assertNotContains(response, reverse('accounts:transaction_edit', args=[self.transaction.pk]))

    def test_account_without_changes_has_no_history(self):
        self.assertNotContains(self.client.get(reverse('accounts:detail', args=[self.member.pk])), 'Úpravy a storna')

    def test_reason_is_required(self):
        for reason in ('', '   '):
            self.assertEqual(self._cancel(reason=reason).status_code, 200)
        self.assertTrue(Transaction.objects.filter(pk=self.transaction.pk).exists())
        self.assertFalse(TransactionChange.objects.exists())

    def test_second_cancellation_finds_nothing(self):
        self._cancel()
        self.assertEqual(self._cancel().status_code, 404)
        self.assertEqual(TransactionChange.objects.count(), 1)

    def test_edit_keeps_the_previous_values(self):
        period = baker.make('account.PaymentPeriod', date_from=date.today(), date_to=date.today() + timedelta(days=60))
        self._edit(transaction_type='COST', amount='300', note='oprava', purpose=Purpose.CLUB_MEMBERSHIP, period=period.pk)

        self.transaction.refresh_from_db()
        self.assertEqual((self.transaction.amount, self.transaction.note), (Decimal(-300), 'oprava'))
        change = self.member.transaction_changes.get()
        self.assertEqual((change.change_type, change.author), (ChangeType.UPDATE, self.admin))
        self.assertEqual((change.amount_before, change.amount_after), (Decimal(500), Decimal(-300)))
        self.assertEqual(
            [(item['before'], item['after']) for item in change.text_changes],
            [('Kredity', 'Oddílový příspěvek'), ('', str(period)), ('hotově', 'oprava')],
        )

        response = self.client.get(reverse('accounts:detail', args=[self.member.pk]))
        self.assertContains(response, 'Poznámka: hotově → oprava')
        self.assertContains(response, 'amount--minus">-300 Kč')

    def test_saving_without_a_change_writes_nothing(self):
        self.assertEqual(self._edit().status_code, 302)
        self.assertFalse(TransactionChange.objects.exists())

    def test_every_change_up_to_the_cancellation_is_kept(self):
        self._edit(amount='400')
        self._edit(amount='300')
        self._cancel()
        changes = list(self.member.transaction_changes.all())
        self.assertEqual([change.change_type for change in changes], [ChangeType.CANCEL, ChangeType.UPDATE, ChangeType.UPDATE])
        self.assertEqual([change.amount_before for change in changes], [Decimal(300), Decimal(400), Decimal(500)])
        self.assertEqual({change.transaction_number for change in changes}, {self.transaction.pk})

    def test_cancelling_needs_its_own_permission(self):
        url = reverse('accounts:transaction_delete', args=[self.transaction.pk])
        editor = self._account('TZL0002', [choices.PERMISSION_VIEW_ACCOUNT, choices.PERMISSION_EDIT_TRANSACTION])
        self.client.force_login(editor)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self._cancel().status_code, 403)
        self.assertTrue(Transaction.objects.filter(pk=self.transaction.pk).exists())
        self.assertNotContains(self.client.get(reverse('accounts:detail', args=[self.member.pk])), url)

        canceller = self._account('TZL0003', [choices.PERMISSION_VIEW_ACCOUNT, choices.PERMISSION_DELETE_TRANSACTION])
        self.client.force_login(canceller)
        response = self.client.get(reverse('accounts:detail', args=[self.member.pk]))
        self.assertContains(response, url)
        self.assertNotContains(response, reverse('accounts:transaction_edit', args=[self.transaction.pk]))
        self.assertEqual(self._cancel().status_code, 302)

    def test_bank_payment_goes_back_among_the_unassigned(self):
        payment = baker.make(BankTransaction, account=self.member, charged=True, amount=700)
        transaction = self.member.transactions.create(amount=700, purpose=Purpose.DEBTS, origin_bank_transaction=payment)
        self.assertContains(
            self.client.get(reverse('accounts:transaction_delete', args=[transaction.pk])), 'Je to platba z banky')
        self._cancel(transaction)
        payment.refresh_from_db()
        self.assertEqual((payment.account, payment.charged), (None, False))

    def test_cancelling_a_payment_over_the_limit_removes_the_entry_rights(self):
        self.member.transactions.create(amount=-2300, purpose=Purpose.OTHER, note='soustředění')
        self.remove_entry_rights_in_oris.assert_not_called()
        self._cancel()
        self.assertEqual(self.member.balance, -2300)
        self.remove_entry_rights_in_oris.assert_called_once()

    def test_costs_of_the_race_that_stay_are_listed(self):
        entry = baker.make('entry.Entry', account=self.member, event__name='Jarní závod', fee=100)
        fee = entry.transactions.create(account=self.member, amount=-100, purpose=Purpose.ENTRY)
        entry.transactions.create(account=self.member, amount=-250, purpose=Purpose.ENTRY_OTHER, note='Autobus')
        response = self.client.get(reverse('accounts:transaction_delete', args=[fee.pk]))
        self.assertContains(response, 'Jarní závod')
        self.assertContains(response, 'Autobus')
        self._cancel(fee)
        self.assertEqual(self.member.transaction_changes.get().before['title'], str(entry.event))
        self.assertEqual(self.member.balance, 250)
