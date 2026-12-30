import uuid
from decimal import Decimal
from unittest import mock

from django.test import TestCase
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.entry.models import Entry


class LeaderKeyTestCase(TestCase):

    def setUp(self):
        self.leader = baker.make('account.Account', leader_key=uuid.uuid4())
        self.other_leader = baker.make('account.Account', leader_key=uuid.uuid4())
        self.event = baker.make('event.Event', leader=self.leader)
        self.entry = baker.make(Entry, event=self.event, fee=200, additional_services=[], debt=Decimal(200))

    def _bills_url(self, key, event=None):
        return reverse('events:bills', args=[(event or self.event).pk, key])

    def _preview_url(self, key, event=None):
        return reverse('events:entries_preview', args=[(event or self.event).pk, key])

    def _post_data(self, debt='1'):
        return {
            'form-TOTAL_FORMS': '1',
            'form-INITIAL_FORMS': '1',
            'form-MIN_NUM_FORMS': '0',
            'form-MAX_NUM_FORMS': '1000',
            'form-0-id': str(self.entry.pk),
            'form-0-debt': debt,
            'form-0-other_debt': '',
            'form-0-debt_note': '',
        }

    def _assert_nothing_changed(self):
        self.entry.refresh_from_db()
        self.event.refresh_from_db()
        self.assertEqual(self.entry.debt, Decimal(200))
        self.assertFalse(self.event.bills_solved)

    def test_post_with_random_key_is_404_and_changes_nothing(self):
        response = self.client.post(self._bills_url(uuid.uuid4()), self._post_data())
        self.assertEqual(response.status_code, 404)
        self._assert_nothing_changed()

    def test_post_with_other_leaders_key_is_404_and_changes_nothing(self):
        response = self.client.post(self._bills_url(self.other_leader.leader_key), self._post_data())
        self.assertEqual(response.status_code, 404)
        self._assert_nothing_changed()

    def test_post_with_event_leaders_key_saves(self):
        response = self.client.post(self._bills_url(self.leader.leader_key), self._post_data())
        self.assertEqual(response.status_code, 302)
        self.event.refresh_from_db()
        self.assertTrue(self.event.bills_solved)

    def test_bills_get_with_other_leaders_key_is_404(self):
        self.assertEqual(self.client.get(self._bills_url(self.other_leader.leader_key)).status_code, 404)

    def test_bills_get_with_event_leaders_key_is_200(self):
        with mock.patch('orienteering_accounts.event.views.ORISClient.get_club_event_balance', return_value=None), \
                mock.patch('orienteering_accounts.event.views.ORISClient.get_event_results', return_value={}):
            response = self.client.get(self._bills_url(self.leader.leader_key))
        self.assertEqual(response.status_code, 200)

    def test_preview_get_with_other_leaders_key_is_404(self):
        self.assertEqual(self.client.get(self._preview_url(self.other_leader.leader_key)).status_code, 404)

    def test_preview_get_with_event_leaders_key_is_200(self):
        self.assertEqual(self.client.get(self._preview_url(self.leader.leader_key)).status_code, 200)

    def test_event_without_leader_is_404_everywhere(self):
        event = baker.make('event.Event', leader=None)
        key = self.leader.leader_key
        self.assertEqual(self.client.get(self._bills_url(key, event)).status_code, 404)
        self.assertEqual(self.client.post(self._bills_url(key, event), self._post_data()).status_code, 404)
        self.assertEqual(self.client.get(self._preview_url(key, event)).status_code, 404)

    def test_shared_leader_key_is_never_a_server_error(self):
        twin = baker.make('account.Account', leader_key=self.leader.leader_key)
        twin_event = baker.make('event.Event', leader=twin)
        self.assertEqual(self.client.get(self._preview_url(self.leader.leader_key)).status_code, 200)
        self.assertEqual(self.client.get(self._preview_url(twin.leader_key, twin_event)).status_code, 200)
        self.assertEqual(self.client.get(self._preview_url(self.leader.leader_key, self.event)).status_code, 200)
        self.assertEqual(self.client.get(self._preview_url(self.other_leader.leader_key, twin_event)).status_code, 404)

    def test_bills_success_for_event_without_leader_is_404(self):
        event = baker.make('event.Event', leader=None, bills_solved=True)
        url = reverse('events:bills_success', args=[event.pk, self.leader.leader_key])
        self.assertEqual(self.client.get(url).status_code, 404)
