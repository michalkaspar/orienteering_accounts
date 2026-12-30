import logging
import typing
from datetime import date

import redis
from django.conf import settings
from django.core.management import BaseCommand

from orienteering_accounts.account.models import Account, YearEndRanking
from orienteering_accounts.oris import choices as oris_choices
from orienteering_accounts.oris.client import ORISClient
from orienteering_accounts.oris.models import UserRanking, Gender
from orienteering_accounts.core.utils import date as date_utils

logger = logging.getLogger(__name__)


class Command(BaseCommand):

    def add_arguments(self, parser):
        parser.add_argument('--date', type=str, help='Date for ranking in YYYY-MM-DD format')

    @staticmethod
    def save_year_end_ranking(date_: date):
        """The better of the forest and the sprint position, the contribution of the club to accommodation depends on it."""
        if (date_.month, date_.day) != (12, 31):
            return
        positions = {}
        for rank_type in (oris_choices.RANKING_FOREST, oris_choices.RANKING_SPRINT):
            for gender in (Gender.MALE, Gender.FEMALE):
                for user in ORISClient.get_ranking(gender=gender, date_=date_, rank_type=rank_type):
                    positions[user.registration_number] = min(user.index, positions.get(user.registration_number, user.index))
        for account in Account.objects.filter(registration_number__in=positions):
            YearEndRanking.objects.update_or_create(
                account=account, year=date_.year, defaults={'position': positions[account.registration_number]}
            )

    @staticmethod
    def save_club_rankings(ranking_db_client, rankings: typing.Dict[str, typing.List[UserRanking]],
                           registration_numbers: typing.Collection[str]):
        """Positions of the club members for their account page, one hash for each kind of the ranking."""
        for key, ranking in rankings.items():
            members = {
                user.registration_number: user.json() for user in ranking
                if user.registration_number in registration_numbers
            }
            if members:
                pipeline = ranking_db_client.pipeline()
                pipeline.delete(key)  # whoever is not in the ranking any more must not keep the old position
                pipeline.hset(key, mapping=members)
                pipeline.execute()

    def handle(self, **options):

        def separate_elite_and_other_users(ranking) -> typing.Tuple[typing.List[UserRanking], typing.List[UserRanking]]:
            elite_users = []
            other_users = []

            for ranking_user in ranking:
                if ranking_user.registration_number in registration_numbers_of_elite_users:
                    ranking_user.licence = "E"
                    elite_users.append(ranking_user)
                else:
                    ranking_user.licence = "C"
                    other_users.append(ranking_user)

                if ranking_user.registration_number in registration_number_to_hosting_club_code:
                    ranking_user.hosting_club_code = registration_number_to_hosting_club_code[ranking_user.registration_number]

            #  Sort Elite users by last name
            elite_users.sort(key=lambda x: x.last_name)

            return elite_users, other_users

        if options.get('date'):
            date_ = date.fromisoformat(options['date'])
        else:
            date_ = date_utils.get_last_date_of_previous_month()
        cache_key = settings.REDIS_SPRINT_RELAY_RANKING_KEY.format(date=date_.isoformat())

        logger.info(f'Import ranking from ORIS to date {date_}')

        man_ranking = ORISClient.get_ranking(gender=Gender.MALE, date_=date_)
        woman_ranking = ORISClient.get_ranking(gender=Gender.FEMALE, date_=date_)
        self.save_year_end_ranking(date_)
        clubs = ORISClient.get_clubs()
        club_hosting = ORISClient.get_club_hosting()

        club_id_to_code = {club.id: club.abbr for club in clubs}
        registration_number_to_hosting_club_code = {
            hosting.from_reg_no: club_id_to_code[hosting.to_club_id] for hosting in club_hosting if hosting.is_valid
        }

        registered_elite_users = ORISClient.get_registered_users(licence='E')
        registered_club_users = ORISClient.get_registered_users(club_id=settings.CLUB_ID)

        registration_numbers_of_elite_users = [user.registration_number for user in registered_elite_users]
        registration_numbers_of_club_users = [user.registration_number for user in registered_club_users]

        #  First separate the elite users from the rest of the users and order them by the last name
        elite_man_ranking_users, other_man_ranking_users = separate_elite_and_other_users(man_ranking)
        elite_woman_ranking_users, other_woman_ranking_users = separate_elite_and_other_users(woman_ranking)

        ranking_db_client = redis.Redis.from_url(f"{settings.REDIS_LOCATION}/{settings.REDIS_RANKING_DB_NUMBER}")
        #  An older ranking is imported only for the sprint relays, the account page keeps the latest one
        if date_ >= date_utils.get_last_date_of_previous_month():
            forest_ranking = [
                user for gender in (Gender.MALE, Gender.FEMALE)
                for user in ORISClient.get_ranking(gender=gender, date_=date_, rank_type=oris_choices.RANKING_FOREST)
            ]
            self.save_club_rankings(ranking_db_client, {
                settings.REDIS_CLUB_USER_FOREST_RANKING_KEY: forest_ranking,
                settings.REDIS_CLUB_USER_RANKING_KEY: man_ranking + woman_ranking,
            }, registration_numbers_of_club_users)

        ranking_db_client.delete(cache_key)

        #  We combine the rankings for man and woman into one list e.g. woman 1, man 1, woman 2, man 2, ...
        #  We don't care if the longer list will be truncated by zip
        for man_ranking_user, woman_ranking_user in zip(
            elite_woman_ranking_users + other_woman_ranking_users,
            elite_man_ranking_users + other_man_ranking_users
        ):
            ranking_db_client.rpush(
                cache_key,
                woman_ranking_user.json(),
                man_ranking_user.json()
            )

        ranking_db_client.expire(cache_key, settings.REDIS_RANKING_CACHE_EXPIRATION)

        logger.info(f'Import of ranking from ORIS finished')
