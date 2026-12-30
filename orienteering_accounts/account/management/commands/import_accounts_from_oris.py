import logging

from django.conf import settings
from django.core.management import BaseCommand
from django.db import transaction

from orienteering_accounts.account.models import Account
from orienteering_accounts.oris.client import ORISClient
from orienteering_accounts.oris import choices as oris_choices

logger = logging.getLogger(__name__)


class Command(BaseCommand):

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run', action='store_true',
            help='Only lists the club members who would get an account thanks to their membership in ORIS',
        )

    def handle(self, **options):
        if options['dry_run']:
            for club_member in Account.get_new_oris_members():
                self.stdout.write(
                    f'{club_member.registration_number} {club_member.last_name} {club_member.first_name}, '
                    f'member {club_member.member_from} - {club_member.member_to}'
                )
            return

        try:
            logger.info(f'Import of registered users from ORIS started')

            registered_ob_users = ORISClient.get_registered_users(sport=oris_choices.SPORT_OB, club_id=settings.CLUB_ID)
            registered_mtbo_users = ORISClient.get_registered_users(sport=oris_choices.SPORT_MTBO, club_id=settings.CLUB_ID)

            for registered_user in registered_ob_users + registered_mtbo_users:
                Account.upsert_from_oris(registered_user)

            # Registered users go first, they come with more details
            if settings.CREATE_ACCOUNTS_FROM_ORIS_MEMBERSHIP:
                for club_member in Account.get_new_oris_members():
                    try:
                        with transaction.atomic():
                            Account.create_from_oris_member(club_member)
                    except Exception:
                        logger.exception(f'Failed to create an account for {club_member.registration_number}')

            logger.info(f'Import of registered users from ORIS finished')
        finally:
            ORISClient.log_request_stats()
