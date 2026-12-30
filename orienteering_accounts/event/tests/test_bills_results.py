import uuid
from datetime import date
from decimal import Decimal
from unittest import mock

import requests
from django.test import TestCase
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.oris.models import Result

CLIENT = 'orienteering_accounts.oris.client.ORISClient.'


class BillsWaitForResultsTestCase(TestCase):

    def setUp(self):
        for name in ('get_event_results', 'get_club_event_balance'):
            patcher = mock.patch(CLIENT + name, return_value={} if name == 'get_event_results' else None)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        for name in ('get_registered_users',):
            patcher = mock.patch(CLIENT + name, return_value=[])
            patcher.start()
            self.addCleanup(patcher.stop)
        self.leader = baker.make('account.Account', leader_key=uuid.uuid4())

    def _open(self, query='', level=4, discipline=2, **kwargs):
        self.event = baker.make(
            'event.Event', leader=self.leader, level={'oris_id': level}, discipline={'oris_id': discipline},
            organizer_1={'abbr': 'XXX', 'name': 'X'}, categories_data={'1': {'Name': 'H12', 'Fee': '100'}}, date=date(2026, 5, 1), **kwargs
        )
        self.child = baker.make('account.Account', registration_number='TZL1501', born_year=15)
        baker.make('entry.Entry', event=self.event, account=self.child, fee=100, category_name='H12', additional_services=[])
        return self._get(query)

    def _get(self, query=''):
        return self.client.get(reverse('events:bills', args=[self.event.pk, self.leader.leader_key]) + query)

    def _person(self, response):
        person = response.context['settlement'].people[0]
        return person.member, person.note

    def test_bills_wait_for_results(self):
        response = self._open()
        self.assertTemplateUsed(response, 'event/event_bills_no_results.html')
        self.assertContains(response, 'without_results=1')

    def test_bills_open_with_results(self):
        self.get_event_results.return_value = {'TZL1501': Result(ClassDesc='H12', RegNo='TZL1501', Time='20:00')}
        self.assertEqual(self._person(self._open()), (Decimal(0), ''))

    def test_runner_missing_in_results_did_not_start(self):
        self.get_event_results.return_value = {'TZL0001': Result(ClassDesc='H12', RegNo='TZL0001', Time='20:00')}
        self.assertEqual(self._person(self._open()), (Decimal(100), 'Neúčast na závodě.'))

    def test_leader_can_continue_without_results(self):
        response = self._open('?without_results=1')
        self.assertEqual(self._person(response), (Decimal(0), ''))

    def test_training_and_multi_stage_events_do_not_wait(self):
        for level, discipline in ((15, 12), (19, 17), (6, 20), (22, 21), (16, 13)):
            with self.subTest(level=level, discipline=discipline):
                self.assertTemplateUsed(self._open(level=level, discipline=discipline), 'event/event_bills.html')
                self.event.delete()
                self.child.delete()

    def test_solved_bills_can_be_reopened(self):
        self._open('?without_results=1')
        baker.make('entry.EntryCost', entry=self.event.entries.get(), key='fee', price=100, club_amount=100)
        type(self.event).objects.update(bills_solved=True)
        self.assertTemplateUsed(self._get(), 'event/event_bills.html')

    def test_bills_solved_the_old_way_are_read_only(self):
        self.assertTemplateUsed(self._open(bills_solved=True), 'event/event_bills_old.html')
        self.client.post(reverse('events:bills', args=[self.event.pk, self.leader.leader_key]), {})
        self.assertFalse(self.event.entries.get().transactions.exists())

    def test_oris_outage_does_not_crash(self):
        self.get_event_results.side_effect = requests.ConnectionError
        self.assertTemplateUsed(self._open(), 'event/event_bills_no_results.html')
        self.assertTemplateUsed(self._get('?without_results=1'), 'event/event_bills.html')
        self.assertEqual(self.get_event_results.call_count, 2)
