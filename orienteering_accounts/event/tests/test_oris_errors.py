from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from model_bakery import baker

from orienteering_accounts.event.models import Event
from orienteering_accounts.event.tests.test_change_detection import _future_list_payload
from orienteering_accounts.oris import choices as oris_choices
from orienteering_accounts.oris.client import ORISError
from orienteering_accounts.oris.models import Event as OrisEvent

CLIENT = 'orienteering_accounts.oris.client.ORISClient'


def _answer(status):
    return mock.Mock(status_code=200, is_redirect=False, headers={}, json=lambda: {'Status': status, 'Data': []})


class ORISErrorsTestCase(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.addCleanup(mock.patch.stopall)

    def _event(self, **kwargs):
        defaults = {'handled': True, 'date': timezone.localdate() + timedelta(days=7), 'entries_synced_at': None}
        event = baker.make('event.Event', **{**defaults, **kwargs})
        entry = baker.make('entry.Entry', event=event, account=baker.make('account.Account'))
        baker.make('account.Transaction', account=entry.account, origin_entry=entry, amount=-150, is_future=True)
        return event

    def test_entries_and_estimated_debts_survive_an_error(self):
        event = self._event()
        get = mock.patch('orienteering_accounts.oris.client.requests.get', return_value=_answer('OK')).start()
        post = mock.patch('orienteering_accounts.oris.client.requests.post', return_value=_answer('Try later')).start()

        Event.reconcile_entries_from_oris()

        event.refresh_from_db()
        self.assertIsNone(event.entries_synced_at)
        self.assertEqual(event.entries.get().transactions.count(), 1)

        # The next run in five minutes does not bother ORIS, a later one catches up
        requests_sent = get.call_count + post.call_count
        Event.reconcile_entries_from_oris()
        self.assertEqual(get.call_count + post.call_count, requests_sent)

        cache.clear()
        post.return_value = _answer('OK')
        Event.reconcile_entries_from_oris()
        self.assertFalse(event.entries.exists())

    def test_one_event_with_an_error_does_not_stop_the_others(self):
        broken, fine = self._event(oris_id=1), self._event(oris_id=2)

        def update_entries(event):
            if event.oris_id == broken.oris_id:
                raise ORISError('ID not valid')
            event.entries_synced_at = timezone.now()
            event.save()

        mock.patch.object(Event, 'update_entries', autospec=True, side_effect=update_entries).start()

        Event.reconcile_entries_from_oris()

        fine.refresh_from_db()
        self.assertIsNotNone(fine.entries_synced_at)

    @override_settings(ORIS_ERROR_RETRY_MINUTES=0)
    def test_import_finds_the_change_again_after_an_error(self):
        oris_event = OrisEvent(**_future_list_payload()['Event_5712'])

        def get_events(sport, **kwargs):
            if sport == oris_choices.SPORT_MTBO:
                raise ORISError('Try later')
            return [oris_event] if sport == oris_choices.SPORT_OB else []

        mock.patch(f'{CLIENT}.get_events', side_effect=get_events).start()
        mock.patch.object(Event, '_refresh_from_oris').start()
        mock.patch.object(Event, '_update_exchange_rate').start()
        update_mock = mock.patch.object(Event, 'update_entries', side_effect=[ORISError('Try later'), None]).start()

        Event.import_from_oris()
        self.assertFalse(Event.objects.exists())

        Event.import_from_oris()
        self.assertTrue(Event.objects.exists())
        self.assertEqual(update_mock.call_count, 2)

    def test_payment_email_waits_and_the_run_goes_on(self):
        event = self._event(entry_date_1=timezone.now() - timedelta(days=1), cancelled=False)
        mock.patch(f'{CLIENT}.get_club_event_balance', side_effect=ORISError('Try later')).start()

        Event.send_payment_info_emails()

        event.refresh_from_db()
        self.assertEqual(event.processing_state, Event.ProcessingType.UNPROCESSED)
