import logging
from datetime import date

from django.conf import settings
from django.core.management import BaseCommand, CommandError
from django.template.loader import render_to_string

from orienteering_accounts.account.membership_check import get_membership_check
from orienteering_accounts.core.utils import emails as email_utils

logger = logging.getLogger(__name__)

# In January and February the members are only registering and paying
FIRST_MONTH = 3


class Command(BaseCommand):
    help = 'E-mails club members from ORIS who are not registered, have not paid or are archived in the IS. Run monthly.'

    def add_arguments(self, parser):
        parser.add_argument('--force', action='store_true', help='Send it in January and February too')

    def handle(self, **options):
        if date.today().month < FIRST_MONTH and not options['force']:
            logger.info('Membership check skipped, members are still registering and paying')
            return

        if not settings.MEMBERSHIP_CHECK_SEND_TO:
            raise CommandError('PROJECT_MEMBERSHIP_CHECK_SEND_TO is not set')

        check = get_membership_check()
        if not check.has_findings:
            logger.info('Membership check found nothing')
            return

        email_utils.send_email(
            recipient_list=settings.MEMBERSHIP_CHECK_SEND_TO,
            subject=f'Kontrola členů v ORISu {check.year}',
            html_content=render_to_string(
                'emails/membership_check.html', {'check': check, 'domain': settings.PROJECT_DOMAIN}
            ),
        )
