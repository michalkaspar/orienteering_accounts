import csv
import time
from collections import Counter, defaultdict
from enum import Enum
from io import StringIO

import requests
import typing
import logging

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from datetime import date, datetime

from pydantic import ValidationError

from orienteering_accounts.oris import choices as oris_choices
from orienteering_accounts.oris.models import RegisteredUser, Event, Entry, EventBalance, Result, LegEntry, BaseEntry, \
    ClubMember, UserRanking, Gender, Club, ClubHosting

logger = logging.getLogger(__name__)

TOO_MANY_REQUESTS = 429

# ORIS throttles clients that fire too many requests in a row, retry such requests instead of failing
ORIS_API_MAX_ATTEMPTS = 5
ORIS_API_RETRY_BACKOFF_SECONDS = 2
ORIS_API_RETRY_MAX_DELAY_SECONDS = 60


class ORISRateLimitExceeded(Exception):
    """Raised when the configured daily ORIS request budget is exhausted."""


class ORISError(requests.RequestException):
    """
    ORIS answered, but with an error instead of the data. The data that come with it are empty, so without
    this exception an error would look like "nobody is entered". It is handled in the same way as an outage.
    """


class ORISClient:

    request_counter = Counter()

    @classmethod
    def reset_request_stats(cls):
        cls.request_counter = Counter()

    @classmethod
    def log_request_stats(cls):
        if not cls.request_counter:
            return

        breakdown = ', '.join(
            f'{endpoint}={count}' for endpoint, count in sorted(cls.request_counter.items())
        )
        logger.info(f'ORIS API requests this run: {sum(cls.request_counter.values())} ({breakdown})')

    @classmethod
    def _incr(cls, key: str, timeout: int) -> int:
        cache.add(key, 0, timeout)

        try:
            return cache.incr(key)
        except ValueError:
            # The key expired between add() and incr(); start the window again.
            cache.set(key, 1, timeout)
            return 1

    @classmethod
    def _consume_request_budget(cls, endpoint: str):
        # Local time so the "daily" budget resets at local midnight, not UTC midnight.
        now = timezone.localtime()

        daily_count = cls._incr(f'oris_api_requests:{now:%Y%m%d}', 60 * 60 * 26)

        if daily_count > settings.ORIS_API_DAILY_REQUEST_BUDGET:
            raise ORISRateLimitExceeded(
                f'Daily ORIS request budget of {settings.ORIS_API_DAILY_REQUEST_BUDGET} '
                f'is exhausted ({daily_count} requests today).'
            )

        minute_count = cls._incr(f'oris_api_requests:{now:%Y%m%d%H%M}', 120)

        if minute_count > settings.ORIS_API_MAX_REQUESTS_PER_MINUTE:
            delay = 60 - now.second
            logger.warning(f'ORIS API per-minute cap reached, waiting {delay} s.')
            time.sleep(delay)

        cls.request_counter[endpoint] += 1

    @classmethod
    def _retry_delay(cls, response, attempt: int) -> float:
        retry_after = response.headers.get('Retry-After')

        if retry_after:
            try:
                return min(max(float(retry_after), 0), ORIS_API_RETRY_MAX_DELAY_SECONDS)
            except ValueError:
                pass

        return min(ORIS_API_RETRY_BACKOFF_SECONDS * 2 ** (attempt - 1), ORIS_API_RETRY_MAX_DELAY_SECONDS)

    @classmethod
    def request_with_retry(cls, request_func, *args, **kwargs):
        for attempt in range(1, ORIS_API_MAX_ATTEMPTS + 1):
            response = request_func(*args, **kwargs)

            if response.status_code != TOO_MANY_REQUESTS or attempt == ORIS_API_MAX_ATTEMPTS:
                return response

            delay = cls._retry_delay(response, attempt)
            logger.warning(
                f'ORIS API throttled the request, retrying in {delay} s '
                f'(attempt {attempt} of {ORIS_API_MAX_ATTEMPTS}).'
            )
            time.sleep(delay)

        return response

    @classmethod
    def make_request(cls, endpoint: str, request_func, url: str, **kwargs):
        cls._consume_request_budget(endpoint)

        response = cls.request_with_retry(request_func, url, **kwargs)
        response.raise_for_status()

        if not response:
            return None

        try:
            response_data = response.json()
        except ValueError:
            # An error page of ORIS comes with the status 200 too
            raise ORISError(f'ORIS API {endpoint}: the answer is not JSON') from None

        status = response_data.get('Status', 'OK')

        # An empty answer (no entries, no events) has the status OK
        if status != 'OK':
            raise ORISError(f'ORIS API {endpoint}: {status}')

        return response_data['Data']

    @classmethod
    def make_get_request(cls, endpoint, params: dict = None, **kwargs):
        params = {'format': 'json', 'method': endpoint, **(params or {})}

        return cls.make_request(endpoint, requests.get, settings.ORIS_API_URL, params=params, **kwargs)

    @classmethod
    def make_club_request(cls, endpoint, params: dict = None, club_key: str = None, **kwargs):
        """
        Request authorized by the club key. It is a POST with everything in the
        body, so that the key never ends up in a URL (access logs, error messages).
        """
        data = {'format': 'json', 'method': endpoint, **(params or {})}
        club_key = club_key or settings.CLUB_KEY

        if club_key:
            data['clubkey'] = club_key

        # requests turns a redirected POST into a GET without the body, ORIS would then get no parameters at all.
        url = settings.ORIS_API_URL.replace('http://', 'https://', 1)

        return cls.make_request(endpoint, cls._post_without_redirect, url, data=data, **kwargs)

    @staticmethod
    def _post_without_redirect(url, **kwargs):
        response = requests.post(url, allow_redirects=False, **kwargs)

        if response.is_redirect:
            raise requests.exceptions.TooManyRedirects(
                f'ORIS API redirects to {response.headers["Location"]}, update PROJECT_ORIS_API_URL.'
            )

        return response

    @classmethod
    def get_registered_users(cls,
                             year: int = None,
                             sport: int = oris_choices.SPORT_OB,
                             club_id: typing.Optional[int] = None,
                             licence: typing.Optional[str] = None,
                             ) -> typing.List[RegisteredUser]:
        year = year or datetime.now().year
        cache_key = settings.ORIS_REGISTRATIONS_CACHE_KEY_PATTERN.format(sport=sport, year=year)
        response_data = cache.get(cache_key)

        if response_data is None:
            response_data = cls.make_get_request('getRegistration', params={'year': year, 'sport': sport})

            if response_data:
                cache.set(cache_key, response_data, settings.ORIS_REGISTRATIONS_CACHE_TIMEOUT)

        registered_users = []

        if not response_data:
            return registered_users

        for reg_id, registered_user_dict in response_data.items():

            if licence and registered_user_dict.get('Lic') != licence:
                continue

            if club_id and registered_user_dict.get('ClubID') != club_id:
                continue

            registered_users.append(RegisteredUser(**registered_user_dict))

        return registered_users

    @classmethod
    def get_events(
        cls,
        sport: int = oris_choices.SPORT_OB,
        include_unofficial_events=0,
        date_from: typing.Optional[date] = None,
        date_to: typing.Optional[date] = None,
        my_club_id: typing.Optional[int] = None,
    ) -> typing.List[Event]:
        params = {
            'sport': sport,
            'all': include_unofficial_events
        }

        if date_from:
            params['datefrom'] = date_from.isoformat()

        if date_to:
            params['dateto'] = date_to.isoformat()

        if my_club_id:
            params['myClubId'] = my_club_id

        response_data = cls.make_get_request('getEventList', params=params)

        events = []

        if response_data:
            for reg_id, event_dict in response_data.items():
                try:
                    events.append(Event(**event_dict))
                except ValidationError:
                    logger.warning('Invalid ORIS event, skipping', exc_info=True)
        return events

    @classmethod
    def get_event(cls, event_id: int) -> Event:
        params = {
            'id': event_id
        }
        response_data = cls.make_get_request('getEvent', params=params)

        return Event(**response_data)

    @classmethod
    def get_event_entries(cls, event_id: int, club_id: int = settings.CLUB_ID) -> typing.List[BaseEntry]:
        params = {
            'eventid': event_id,
            'clubid': club_id
        }
        # ORIS returns the entries to anyone, the club notes only with the club key.
        response_data = cls.make_club_request('getEventEntries', params=params)

        entries = []

        if response_data:
            for entry_id, entry_dict in response_data.items():
                if entry_dict.get('UserID'):
                    entries.append(Entry(**entry_dict))
                elif entry_dict.get('Legs'):
                    for leg_id, leg_dict in entry_dict.get('Legs', {}).items():
                        entry_dict.update(**leg_dict)
                        entries.append(LegEntry(**entry_dict))

        return entries

    @classmethod
    def get_event_results(cls, event_id: int, club_id: int = settings.CLUB_ID) -> typing.Dict[str, Result]:
        params = {
            'eventid': event_id,
            'clubid': club_id
        }
        response_data = cls.make_get_request('getEventResults', params=params)

        results = {}
        if response_data:
            for result_id, result_dict in response_data.items():
                result = Result(**result_dict)
                results[result.registration_number] = result

        return results

    @classmethod
    def get_event_additional_services(cls, event_id: int, club_id: int = settings.CLUB_ID) -> typing.Dict[int, typing.List]:
        params = {
            'eventid': event_id,
            'clubid': club_id
        }
        response_data = cls.make_get_request('getEventServiceEntries', params=params)

        additional_services = defaultdict(list)

        if response_data:
            for _, service_dict in response_data.items():
                additional_services[int(service_dict['UserID'])].append(service_dict)

        return additional_services

    @classmethod
    def set_club_entry_rights(cls, user_id: int, club_member_id: int, can_entry_self: bool, club_key: typing.Optional[str] = None):
        params = {
            'clubuser': club_member_id
        }

        club_member = cls.get_club_member(user_id, club_key=club_key)

        params.update(self=int(can_entry_self), other=club_member.allow_entry_other)

        response = cls.make_club_request('setClubEntryRights', params=params, club_key=club_key)

        # AllowEntrySelf just changed, so the cached roster is stale.
        cls.invalidate_club_members_cache()

        return response

    @classmethod
    def get_club_event_balance(cls, event_id: int, club_id: int = settings.CLUB_ID) -> typing.Optional[EventBalance]:
        params = {
            'eventid': event_id
        }
        response_data = cls.make_get_request('getEventBalance', params=params)

        if response_data:
            for _, club_dict in response_data['Clubs'].items():
                if club_dict['ClubID'] == club_id:
                    return EventBalance(currency=response_data.get('Currency', 'CZK'), **club_dict)

        return None

    @classmethod
    def get_club_members(cls, club_key: typing.Optional[str] = None) -> typing.Dict[int, ClubMember]:
        response_data = cache.get(settings.ORIS_CLUB_USER_LIST_CACHE_KEY)

        if response_data is None:
            response_data = cls.make_club_request('getClubUserList', club_key=club_key)

            if response_data:
                # An empty payload means ORIS hiccupped; caching it would starve
                # every caller for a full hour.
                cache.set(
                    settings.ORIS_CLUB_USER_LIST_CACHE_KEY,
                    response_data,
                    settings.ORIS_CLUB_USER_LIST_CACHE_TIMEOUT,
                )

        club_members = {}

        for _, club_user_dict in (response_data or {}).get('ClubMembers', {}).items():
            try:
                club_member = ClubMember(**club_user_dict)
            except ValidationError:
                logger.warning('Invalid ORIS club member, skipping', exc_info=True)
                continue
            club_members[club_member.user_id] = club_member

        return club_members

    @classmethod
    def invalidate_club_members_cache(cls):
        cache.delete(settings.ORIS_CLUB_USER_LIST_CACHE_KEY)

    @classmethod
    def get_club_member(cls, user_id: int, club_key: typing.Optional[str] = None) -> typing.Optional[ClubMember]:
        return cls.get_club_members(club_key=club_key).get(int(user_id))

    # Our name of a detail of a person and its name in the ORIS API
    PERSON_REQUIRED = {
        'first_name': 'firstname', 'last_name': 'lastname', 'email': 'email', 'street': 'street', 'city': 'city',
        'zip_code': 'zip', 'country': 'country',
    }
    PERSON_OPTIONAL = {
        'phone': 'phone', 'address_gps_lon': 'gpslon', 'address_gps_lat': 'gpslat', 'iof_id': 'iofid',
        'si': 'si', 'si_sport': 'sisport', 'si_type': 'sitype',
        'si2': 'si2', 'si_sport2': 'sisport2', 'si_type2': 'sitype2',
        'si3': 'si3', 'si_sport3': 'sisport3', 'si_type3': 'sitype3',
    }

    @classmethod
    def edit_person(cls, member: ClubMember, changes: dict):
        """
        Changes the details of a person. The documentation does not say what ORIS does with the parameters left out,
        so everything that is filled in goes there and only the empty details that stay empty do not.
        """
        values = {**member.dict(), **changes}
        params = {'userid': member.user_id}
        params.update({param: values[name] for name, param in cls.PERSON_REQUIRED.items()})
        params.update({
            param: values[name] for name, param in cls.PERSON_OPTIONAL.items() if values[name] or name in changes
        })

        try:
            return cls.make_club_request('editPerson', params=params, timeout=30)
        except ORISError as error:
            # The caller reads the person back and says which details ORIS did not take
            logger.warning(error)
        finally:
            # Even a request without an answer may have changed something
            cls.invalidate_club_members_cache()

    @classmethod
    def get_ranking(cls, gender: Gender, date_: typing.Optional[date], sport: int = oris_choices.SPORT_OB,
                    rank_type: int = oris_choices.RANKING_SPRINT) -> typing.List[UserRanking]:
        url = f'{settings.ORIS_URL}ranking_export?date={date_.isoformat()}&sport={sport}&gender={gender}&ranktype={rank_type}&csv=1'

        response = cls.request_with_retry(requests.get, url)
        response.raise_for_status()

        csv_data = response.text.encode(response.encoding).decode('utf-8')
        csv_reader = csv.DictReader(
            StringIO(csv_data),
            delimiter=';',
            fieldnames=['index', 'last_name', 'first_name', 'registration_number', 'points', 'coefficient', 'last_index']
        )
        next(csv_reader)    # skip header

        rankings = [UserRanking(**row, date=date_, gender=gender) for row in csv_reader]
        return [r for r in rankings if r.registration_number and (int(r.registration_number[5]) >= 5) == (gender == Gender.FEMALE)]

    @classmethod
    def get_clubs(cls) -> typing.List[Club]:
        response_data = cls.make_get_request('getCSOSClubList')

        clubs = []

        if response_data:
            for _, club_dict in response_data.items():
                clubs.append(Club(**club_dict))

        return clubs

    @classmethod
    def get_club_hosting(cls, sport: int = oris_choices.SPORT_OB, year: int = None) -> typing.List[ClubHosting]:
        params = {
            'sport': sport,
            'year': year or date.today().year
        }
        try:
            response_data = cls.make_get_request('getClubHosting', params=params)
        except ORISError as error:
            # ORIS returns an error until the registrations of the year are open
            logger.warning(error)
            response_data = None

        club_hosting = []

        if response_data:
            for _, club_hosting_dict in response_data.items():
                club_hosting.append(ClubHosting(**club_hosting_dict))

        return club_hosting
