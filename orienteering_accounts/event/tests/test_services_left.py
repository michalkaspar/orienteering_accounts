from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from model_bakery import baker

from orienteering_accounts.account import signals
from orienteering_accounts.account.models import Account, Transaction
from orienteering_accounts.entry.models import Entry
from orienteering_accounts.event.models import Event
from orienteering_accounts.event.tests.test_update_entries import _oris_entry, _service

ORIS_CLIENT = 'orienteering_accounts.oris.client.ORISClient'


class ServicesLeftTestCase(TestCase):
    """The member cancels the race entry in ORIS and the additional services stay ordered."""

    def setUp(self):
        signals._pending_balance_checks.clear()
        for method in [
            'send_debts_payment_info_email', 'send_entry_rights_removed_info_email', 'remove_from_google_workspace_group',
            'remove_entry_rights_in_oris', 'add_entry_rights_in_oris',
        ]:
            self._patch(patch.object(Account, method))
        # The member pays half of the entry fee
        self._patch(patch.object(Entry, 'get_entry_fee_rule', return_value=(Decimal('0.5'), '', False)))

        self.account = baker.make(
            'account.Account', oris_id=1111, registration_number='AAA0001', email='member@example.com', email2='parent@example.com'
        )
        self.event = baker.make(
            'event.Event', oris_id=77, name='Jarní závod', date=date(2030, 5, 4), exchange_rate=Decimal('1'),
            categories_data={'1': {'Name': 'M21', 'Fee': '200'}, '2': {'Name': 'M35', 'Fee': '300'}},
        )
        self.race = [_oris_entry(user_id=1111)]
        self.services = {1111: [_service(1111, 'AAA0001', name='Tričko', total_fee='100')]}

    def _patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def _sync(self, entries, services):
        with patch(f'{ORIS_CLIENT}.get_event_entries', return_value=entries), \
                patch(f'{ORIS_CLIENT}.get_event_additional_services', return_value=services), \
                self.captureOnCommitCallbacks(execute=True):
            self.event.update_entries()

    def _amounts(self):
        return {t.purpose: t.amount for t in self.account.transactions.all()}

    # ---------- Payments ----------

    def test_cancelled_race_entry_is_no_longer_charged(self):
        self._sync(self.race, self.services)
        self.assertEqual(self.account.balance, Decimal('-200'))

        self._sync([], self.services)

        self.assertEqual(self._amounts(), {
            Transaction.TransactionPurpose.ENTRY: Decimal('0'),
            Transaction.TransactionPurpose.ENTRY_OTHER: Decimal('-100'),
        })
        self.assertEqual(self.account.balance, Decimal('-100'))

    def test_race_entry_added_to_ordered_services_is_charged(self):
        self._sync([], self.services)
        self.assertEqual(self.account.balance, Decimal('-100'))

        self._sync(self.race, self.services)

        self.assertEqual(self.account.balance, Decimal('-200'))

    def test_changed_category_changes_the_charge(self):
        self._sync(self.race, {})
        self._sync([_oris_entry(user_id=1111, ClassDesc='M35', Fee=300)], {})

        self.assertEqual(self.account.balance, Decimal('-150'))

    def test_settled_race_is_not_changed(self):
        self._sync(self.race, self.services)
        self.account.transactions.update(is_future=False)

        self._sync([], self.services)

        self.assertEqual(self.account.balance, Decimal('-200'))

    # ---------- E-mail ----------

    def test_member_is_told_once_about_the_services_left(self):
        self._sync(self.race, self.services)
        self.assertEqual(mail.outbox, [])

        self._sync([], self.services)
        self._sync([], self.services)

        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ['member@example.com', 'parent@example.com'])
        self.assertIn('Jarní závod', message.subject)
        self.assertIn('Tričko (100 Kč)', message.body)
        self.assertIn(self.event.oris_url, message.body)

    def test_no_email_when_only_services_were_ordered(self):
        self._sync([], self.services)
        self._sync([], self.services)

        self.assertEqual(mail.outbox, [])

    def test_no_email_when_services_are_cancelled_too(self):
        self._sync(self.race, self.services)
        self._sync([], {})

        self.assertEqual(mail.outbox, [])

    def test_no_email_for_cancelled_event(self):
        self._sync(self.race, self.services)
        self.event.cancelled = True
        self._sync([], self.services)

        self.assertEqual(mail.outbox, [])

    @override_settings(EMAIL_SKIP_REGISTRATION_NUMBERS=['AAA0001'])
    def test_no_email_for_skipped_member(self):
        self._sync(self.race, self.services)
        self._sync([], self.services)

        self.assertEqual(mail.outbox, [])

    def test_failed_email_does_not_stop_the_sync(self):
        self._sync(self.race, self.services)

        with patch.object(Event, 'send_services_left_email', side_effect=OSError), \
                self.assertLogs('orienteering_accounts.event.models', level='ERROR'):
            self._sync([], self.services)

        self.assertTrue(self.event.entries.get().services_only)
