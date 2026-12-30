from datetime import date
from unittest import mock

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from freezegun import freeze_time
from model_bakery import baker

from orienteering_accounts.account.models import Account
from orienteering_accounts.oris import choices as oris_choices
from orienteering_accounts.oris.models import Gender, UserRanking

COMMAND = 'orienteering_accounts.account.management.commands.import_ranking_from_oris.'


class FakeRedis:
    """Only what the import and the account page need, so that the test does not touch a real database."""

    def __init__(self):
        self.hashes, self.lists = {}, {}

    def pipeline(self):
        return self

    def execute(self):
        pass

    def delete(self, key):
        self.hashes.pop(key, None)
        self.lists.pop(key, None)

    def hset(self, key, mapping):
        self.hashes.setdefault(key, {}).update(mapping)

    def hget(self, key, field):
        return self.hashes.get(key, {}).get(field)

    def rpush(self, key, *values):
        self.lists.setdefault(key, []).extend(values)

    def expire(self, key, seconds):
        pass


def make_ranking(number: str, index: int, gender: Gender, date_: date) -> UserRanking:
    return UserRanking(
        index=index, date=date_, first_name='Petr', last_name='Vzor', points='43365.0', registration_number=number,
        coefficient='1', last_index=index + 1, gender=gender)


@freeze_time('2026-12-05')
class RankingsTestCase(TestCase):

    def setUp(self):
        self.member = baker.make(Account, is_superuser=True, registration_number='TZL7501')
        self.client.force_login(self.member)
        self.redis = FakeRedis()
        for target in (COMMAND + 'redis.Redis.from_url', 'orienteering_accounts.account.models.redis.StrictRedis.from_url'):
            patcher = mock.patch(target, return_value=self.redis)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _import(self, forest: int = None, sprint: int = None, **options):
        def get_ranking(gender, date_, rank_type=oris_choices.RANKING_SPRINT):
            index = {oris_choices.RANKING_FOREST: forest, oris_choices.RANKING_SPRINT: sprint}[rank_type]
            others = [make_ranking('ABC7501' if gender == Gender.MALE else 'ABC7551', 1, gender, date_)]
            return others + ([make_ranking('TZL7501', index, gender, date_)] if index and gender == Gender.MALE else [])

        with mock.patch.multiple(
            COMMAND + 'ORISClient', get_ranking=get_ranking, get_clubs=mock.Mock(return_value=[]),
            get_club_hosting=mock.Mock(return_value=[]),
            get_registered_users=lambda club_id=None, licence=None: [mock.Mock(registration_number='TZL7501')] if club_id else [],
        ):
            call_command('import_ranking_from_oris', **options)

    def _positions(self):
        return {str(name): ranking.index for name, ranking in self.member.rankings}

    def test_page_names_both_rankings(self):
        self._import(forest=57, sprint=48)
        page = self.client.get(reverse('accounts:detail', args=[self.member.pk]))
        for text in ('Lesní ranking (30.11.2026)', '57. místo', 'minule 58.', 'Sprintový ranking (30.11.2026)', '48. místo'):
            self.assertContains(page, text)

    def test_member_only_in_one_ranking(self):
        # The list for the sprint relays ends with the shorter of the two genders, the account page must not
        self._import(sprint=48)
        self.assertEqual(self._positions(), {'Sprintový ranking': 48})
        self.assertEqual(len(self.redis.lists['sprint_relay_ranking_2026-11-30']), 2)

    def test_older_ranking_does_not_replace_the_latest_one(self):
        self._import(forest=57, sprint=48)
        self._import(forest=90, sprint=91, date='2026-06-30')
        self.assertEqual(self._positions(), {'Lesní ranking': 57, 'Sprintový ranking': 48})
        self.assertIn('sprint_relay_ranking_2026-06-30', self.redis.lists)

    def test_position_disappears_with_the_member(self):
        self._import(forest=57, sprint=48)
        self.redis.hashes['club_user_ranking']['TZL7502'] = 'old'
        self._import(forest=57, sprint=48)
        self.assertEqual(list(self.redis.hashes['club_user_ranking']), ['TZL7501'])
