from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from model_bakery import baker

from orienteering_accounts.account.models import Account, Transaction
from orienteering_accounts.event.models import Event
from orienteering_accounts.event.tests import fixtures
from orienteering_accounts.oris import choices as oris_choices
from orienteering_accounts.oris.models import Entry as OrisEntry, Event as OrisEvent

CLIENT = 'orienteering_accounts.oris.client.ORISClient.'


@override_settings(EVENT_PAYMENT_EMAILS_SEND_TO=['pokladna@example.com'])
class CancelledEventTestCase(TestCase):

    def setUp(self):
        self.account = baker.make(
            Account, oris_id=1111, registration_number='TZL0001', born_year=80, init_balance=0, email='clen@example.com',
        )
        self.mocks = {}
        for name in ('get_events', 'get_event', 'get_event_entries', 'get_event_additional_services', 'get_club_event_balance'):
            patcher = mock.patch(CLIENT + name)
            self.mocks[name] = patcher.start()
            self.addCleanup(patcher.stop)
        self.mocks['get_event_entries'].return_value = [OrisEntry(
            ID=42, UserID=1111, ClassID=7, ClassDesc='H21', CreatedDateTime='2026-01-01T10:00:00+01:00',
            UpdatedDateTime=None, Fee=200, RentSI=False, ClubNote='',
        )]
        self.mocks['get_event_additional_services'].return_value = {}
        self.mocks['get_club_event_balance'].return_value = SimpleNamespace(
            to_be_paid=200, total=200, paid=0, currency='CZK', payment_vs='1'
        )

    def _run(self, cancelled, days=7):
        event = OrisEvent(**{
            **list(fixtures.ORIS_EVENTS_RESPONSE_DATA.values())[0],
            'Date': (timezone.localdate() + timedelta(days=days)).isoformat(),
            'Cancelled': cancelled,
            'EntryDate1': (timezone.now() - timedelta(days=1)).isoformat(),
            'Classes': {'1': {'Name': 'H21', 'Fee': '200'}},
        })
        self.mocks['get_events'].side_effect = lambda **kwargs: [event] if kwargs['sport'] == oris_choices.SPORT_OB else []
        self.mocks['get_event'].return_value = event
        with self.captureOnCommitCallbacks(execute=True):
            call_command('process_events')
        return Event.objects.get()

    def _treasurer_emails(self):
        return [message for message in mail.outbox if message.to == ['pokladna@example.com']]

    def test_running_event_asks_for_payment(self):
        self._run('0')
        self.assertEqual(len(self._treasurer_emails()), 1)
        self.assertEqual(self.account.balance, Decimal(-100))

    def test_cancelled_event_costs_nothing(self):
        event = self._run('1')
        self.assertEqual((self.account.balance, self._treasurer_emails(), event.handled), (0, [], False))

    def test_later_cancellation_removes_estimated_debts_and_keeps_entries(self):
        self._run('0')
        event = self._run('1')
        self.assertEqual((self.account.balance, event.entries.count()), (0, 1))

    def test_renewed_event_gets_its_debts_back(self):
        self._run('0')
        self._run('1')
        event = self._run('0')
        self.assertEqual((self.account.balance, event.entries.count()), (Decimal(-100), 1))

    def test_confirmed_bills_stay(self):
        self._run('0')
        Transaction.objects.update(is_future=False)
        self._run('1', days=-1)
        self.assertEqual(self.account.balance, Decimal(-100))

    def test_leader_is_not_asked_for_bills(self):
        leader = baker.make(Account, email='vedouci@example.com', leader_key='6f3f7f43-0b3e-4c0e-a3a4-0d3cbb0c5f11')
        for state in ('PAYMENT_INFO_EMAIL_SENT', 'LEADER_EMAIL_SENT'):
            event = baker.make(
                Event, leader=leader, handled=True, cancelled=True, processing_state=state,
                date=timezone.localdate() - timedelta(days=1), entry_date_1=timezone.now() - timedelta(days=9),
            )
            baker.make('entry.Entry', event=event, services_only=False, additional_services=[])
        Event.send_leader_entries_emails()
        Event.send_leader_debts_emails()
        self.assertEqual(mail.outbox, [])
