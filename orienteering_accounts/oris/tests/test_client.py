from unittest import mock
from datetime import date

from django.core.cache import cache
from django.test import TestCase, override_settings
from requests.exceptions import HTTPError, TooManyRedirects

from orienteering_accounts.oris import client as oris_client
from orienteering_accounts.oris.client import ORISClient, ORISError
from orienteering_accounts.oris.tests import fixtures


def _response(status_code, headers=None, json_data=None):
    response = mock.Mock()
    response.status_code = status_code
    response.headers = headers or {}
    response.json.return_value = json_data or {'Data': {}}
    response.raise_for_status.side_effect = (
        HTTPError(f'{status_code} Client Error') if status_code >= 400 else None
    )
    return response


class ORISClientRetryTestCase(TestCase):

    def setUp(self):
        sleep_patcher = mock.patch('orienteering_accounts.oris.client.time.sleep')
        self.sleep_mock = sleep_patcher.start()
        self.addCleanup(sleep_patcher.stop)

    def test_retries_throttled_request_until_it_succeeds(self):
        request_func = mock.Mock(side_effect=[_response(429), _response(429), _response(200)])

        response = ORISClient.request_with_retry(request_func, 'https://oris.example.com/API/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(request_func.call_count, 3)
        self.assertEqual([call.args[0] for call in self.sleep_mock.call_args_list], [2, 4])

    def test_does_not_retry_successful_request(self):
        request_func = mock.Mock(return_value=_response(200))

        ORISClient.request_with_retry(request_func, 'https://oris.example.com/API/')

        self.assertEqual(request_func.call_count, 1)
        self.sleep_mock.assert_not_called()

    def test_does_not_retry_other_error_responses(self):
        request_func = mock.Mock(return_value=_response(404))

        response = ORISClient.request_with_retry(request_func, 'https://oris.example.com/API/')

        self.assertEqual(response.status_code, 404)
        self.assertEqual(request_func.call_count, 1)

    def test_gives_up_after_max_attempts(self):
        request_func = mock.Mock(return_value=_response(429))

        response = ORISClient.request_with_retry(request_func, 'https://oris.example.com/API/')

        self.assertEqual(response.status_code, 429)
        self.assertEqual(request_func.call_count, oris_client.ORIS_API_MAX_ATTEMPTS)
        self.assertEqual(self.sleep_mock.call_count, oris_client.ORIS_API_MAX_ATTEMPTS - 1)

    def test_respects_retry_after_header(self):
        request_func = mock.Mock(side_effect=[_response(429, headers={'Retry-After': '7'}), _response(200)])

        ORISClient.request_with_retry(request_func, 'https://oris.example.com/API/')

        self.sleep_mock.assert_called_once_with(7)

    def test_caps_retry_after_header(self):
        request_func = mock.Mock(side_effect=[_response(429, headers={'Retry-After': '3600'}), _response(200)])

        ORISClient.request_with_retry(request_func, 'https://oris.example.com/API/')

        self.sleep_mock.assert_called_once_with(oris_client.ORIS_API_RETRY_MAX_DELAY_SECONDS)

    def test_make_request_retries_throttled_request(self):
        with mock.patch('orienteering_accounts.oris.client.requests.get') as get_mock:
            get_mock.side_effect = [_response(429), _response(200, json_data={'Data': {'foo': 'bar'}})]

            data = ORISClient.make_get_request('getEventServiceEntries', params={'eventid': 1})

        self.assertEqual(data, {'foo': 'bar'})
        self.assertEqual(get_mock.call_count, 2)

    def test_make_request_raises_when_throttling_does_not_stop(self):
        with mock.patch('orienteering_accounts.oris.client.requests.get') as get_mock:
            get_mock.return_value = _response(429)

            with self.assertRaises(HTTPError):
                ORISClient.make_get_request('getEventServiceEntries', params={'eventid': 1})

        self.assertEqual(get_mock.call_count, oris_client.ORIS_API_MAX_ATTEMPTS)


class ClubMembersCacheTestCase(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.response_data = fixtures.club_user_list_response(
            fixtures.club_member_payload(390, 11, 'TZL6666', 'chuck@example.com'),
            fixtures.club_member_payload(377, 12, 'TZL9999', 'rocky@example.com'),
        )

    def test_roster_is_fetched_once_for_repeated_lookups(self):
        with mock.patch.object(ORISClient, 'make_club_request', return_value=self.response_data) as request_mock:
            first = ORISClient.get_club_member(390)
            second = ORISClient.get_club_member(377)

        self.assertEqual(request_mock.call_count, 1)
        self.assertEqual(first.email, 'chuck@example.com')
        self.assertEqual(second.email, 'rocky@example.com')

    def test_unknown_member_returns_none(self):
        with mock.patch.object(ORISClient, 'make_club_request', return_value=self.response_data):
            self.assertIsNone(ORISClient.get_club_member(999))

    def test_empty_response_is_not_cached(self):
        with mock.patch.object(ORISClient, 'make_club_request', return_value={}) as request_mock:
            ORISClient.get_club_member(390)
            ORISClient.get_club_member(390)

        self.assertEqual(request_mock.call_count, 2)

    def test_setting_entry_rights_invalidates_the_roster(self):
        with mock.patch.object(ORISClient, 'make_club_request', return_value=self.response_data) as request_mock:
            ORISClient.set_club_entry_rights(390, 11, can_entry_self=True)
            ORISClient.get_club_member(390)

        # roster, setClubEntryRights, roster again
        self.assertEqual(request_mock.call_count, 3)

    def test_malformed_row_is_skipped_but_valid_members_are_still_returned(self):
        malformed_member = fixtures.club_member_payload(391, 13, 'TZL0000', 'malformed@example.com')
        del malformed_member['Email']
        response_data = fixtures.club_user_list_response(
            fixtures.club_member_payload(390, 11, 'TZL6666', 'chuck@example.com'),
            malformed_member,
        )

        with mock.patch.object(ORISClient, 'make_club_request', return_value=response_data):
            club_members = ORISClient.get_club_members()

        self.assertEqual(list(club_members.keys()), [390])
        self.assertEqual(club_members[390].email, 'chuck@example.com')


class ClubKeyRequestTestCase(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch('orienteering_accounts.oris.client.requests.post')
        self.post_mock = patcher.start()
        self.addCleanup(patcher.stop)
        self.post_mock.return_value = self._ok({})

    def _ok(self, data):
        response = _response(200, json_data={'Data': data})
        response.is_redirect = False
        return response

    @override_settings(CLUB_KEY='secret', ORIS_API_URL='https://oris.example.com/API/')
    def test_entries_are_authorized_by_the_club_key_in_the_body(self):
        self.post_mock.return_value = self._ok({'Entry_1': {
            'ID': '1', 'ClassID': '2', 'ClassDesc': 'H21', 'UserID': '390', 'Fee': '100', 'RentSI': '0',
            'CreatedDateTime': '2026-12-01 10:00:00', 'UpdatedDateTime': '', 'ClubNote': 'jede autobusem',
        }})

        entries = ORISClient.get_event_entries(5, club_id=183)

        self.assertEqual(entries[0].oris_club_note, 'jede autobusem')
        self.post_mock.assert_called_once_with('https://oris.example.com/API/', allow_redirects=False, data={
            'format': 'json', 'method': 'getEventEntries', 'eventid': 5, 'clubid': 183, 'clubkey': 'secret',
        })

    @override_settings(CLUB_KEY='secret', ORIS_API_URL='https://oris.example.com/API/')
    def test_entry_rights_are_sent_in_the_body(self):
        roster = fixtures.club_user_list_response(fixtures.club_member_payload(390, 11, 'TZL6666', 'chuck@example.com'))
        self.post_mock.side_effect = [self._ok(roster), self._ok({})]

        ORISClient.set_club_entry_rights(390, 11, can_entry_self=False)

        self.assertEqual([call.kwargs['data']['method'] for call in self.post_mock.call_args_list],
                         ['getClubUserList', 'setClubEntryRights'])
        for call in self.post_mock.call_args_list:
            self.assertEqual(call.kwargs['data']['clubkey'], 'secret')
            self.assertNotIn('params', call.kwargs)
        self.assertEqual(self.post_mock.call_args.kwargs['data']['self'], 0)
        self.assertEqual(self.post_mock.call_args.kwargs['data']['clubuser'], 11)

    @override_settings(CLUB_KEY='', ORIS_API_URL='https://oris.example.com/API/')
    def test_missing_club_key_is_not_sent(self):
        ORISClient.get_event_entries(5)

        self.assertNotIn('clubkey', self.post_mock.call_args.kwargs['data'])

    @override_settings(CLUB_KEY='secret', ORIS_API_URL='http://oris.example.com/API/')
    def test_club_key_is_sent_over_https_only(self):
        ORISClient.get_event_entries(5)

        self.assertEqual(self.post_mock.call_args.args[0], 'https://oris.example.com/API/')

    @override_settings(CLUB_KEY='secret', ORIS_API_URL='https://old.example.com/API/')
    def test_redirect_fails_with_a_clear_message(self):
        response = _response(301, headers={'Location': 'https://new.example.com/'})
        response.is_redirect = True
        self.post_mock.return_value = response

        with self.assertRaisesMessage(TooManyRedirects, 'PROJECT_ORIS_API_URL'):
            ORISClient.get_event_entries(5)


class RegisteredUsersCacheTestCase(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.response_data = {
            'Reg_1': {
                'RegNo': 'TZL6666', 'UserID': '390', 'Lic': 'C', 'FirstName': 'Chuck',
                'LastName': 'Norris', 'SI': '7207026', 'Paid': '1', 'ClubID': 1,
                'Gender': 'M', 'Born': '70', 'Fee': '60',
            },
        }

    def test_registrations_are_fetched_once_per_sport_and_year(self):
        with mock.patch.object(ORISClient, 'make_get_request', return_value=self.response_data) as request_mock:
            ORISClient.get_registered_users(year=2026, sport=1)
            ORISClient.get_registered_users(year=2026, sport=1, licence='C')

        self.assertEqual(request_mock.call_count, 1)

    def test_different_sport_is_fetched_separately(self):
        with mock.patch.object(ORISClient, 'make_get_request', return_value=self.response_data) as request_mock:
            ORISClient.get_registered_users(year=2026, sport=1)
            ORISClient.get_registered_users(year=2026, sport=3)

        self.assertEqual(request_mock.call_count, 2)


class RequestBudgetTestCase(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        ORISClient.reset_request_stats()
        self.addCleanup(ORISClient.reset_request_stats)

    @override_settings(ORIS_API_DAILY_REQUEST_BUDGET=2)
    def test_exhausting_the_daily_budget_raises(self):
        with mock.patch('orienteering_accounts.oris.client.requests.get', return_value=_response(200)):
            ORISClient.make_get_request('getVersion')
            ORISClient.make_get_request('getVersion')

            with self.assertRaises(oris_client.ORISRateLimitExceeded):
                ORISClient.make_get_request('getVersion')

    @override_settings(ORIS_API_MAX_REQUESTS_PER_MINUTE=1)
    def test_exceeding_the_per_minute_cap_sleeps_instead_of_failing(self):
        with mock.patch('orienteering_accounts.oris.client.time.sleep') as sleep_mock:
            with mock.patch('orienteering_accounts.oris.client.requests.get', return_value=_response(200)):
                ORISClient.make_get_request('getVersion')
                ORISClient.make_get_request('getVersion')

        sleep_mock.assert_called_once()

    def test_requests_are_counted_per_method(self):
        with mock.patch('orienteering_accounts.oris.client.requests.get', return_value=_response(200)):
            ORISClient.make_get_request('getEventList')
            ORISClient.make_get_request('getEventList')
            ORISClient.make_get_request('getEvent')

        self.assertEqual(ORISClient.request_counter['getEventList'], 2)
        self.assertEqual(ORISClient.request_counter['getEvent'], 1)


class EventListParamsTestCase(TestCase):

    def test_window_and_club_id_are_sent(self):
        with mock.patch.object(ORISClient, 'make_get_request', return_value={}) as request_mock:
            ORISClient.get_events(
                sport=1,
                include_unofficial_events=1,
                date_from=date(2026, 9, 8),
                date_to=date(2027, 1, 20),
                my_club_id=204,
            )

        request_mock.assert_called_once_with('getEventList', params={
            'sport': 1,
            'all': 1,
            'datefrom': '2026-09-08',
            'dateto': '2027-01-20',
            'myClubId': 204,
        })

    def test_optional_params_are_omitted(self):
        with mock.patch.object(ORISClient, 'make_get_request', return_value={}) as request_mock:
            ORISClient.get_events(sport=1)

        request_mock.assert_called_once_with('getEventList', params={'sport': 1, 'all': 0})


class ORISErrorTestCase(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch('orienteering_accounts.oris.client.requests.get')
        self.get_mock = patcher.start()
        self.addCleanup(patcher.stop)

    def test_error_is_not_taken_for_empty_data(self):
        self.get_mock.return_value = _response(200, json_data={'Status': 'ID not valid', 'Data': []})

        with self.assertRaisesMessage(ORISError, 'ID not valid'):
            ORISClient.get_event_additional_services(1)

    def test_empty_data_without_an_error_are_fine(self):
        self.get_mock.return_value = _response(200, json_data={'Status': 'OK', 'Data': []})

        self.assertEqual(ORISClient.get_event_additional_services(1), {})

    def test_error_page_instead_of_json(self):
        response = _response(200)
        response.json.side_effect = ValueError
        self.get_mock.return_value = response

        with self.assertRaises(ORISError):
            ORISClient.get_event_additional_services(1)

    def test_hosting_is_empty_until_the_registrations_are_open(self):
        self.get_mock.return_value = _response(200, json_data={'Status': 'Registration setting not found', 'Data': []})

        self.assertEqual(ORISClient.get_club_hosting(year=2035), [])
