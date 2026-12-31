import logging

from django.conf import settings
from django.core.cache import cache
from django.core.management import BaseCommand, CommandError
from django.template.loader import render_to_string

from orienteering_accounts.account.google_group_check import get_google_group_check
from orienteering_accounts.core.utils import emails as email_utils

logger = logging.getLogger(__name__)

REPORTED_CACHE_KEY = 'google_group_check_reported'


class Command(BaseCommand):
    help = 'E-mails the differences between the Google group and the IS, only when they have changed. Run nightly.'

    def add_arguments(self, parser):
        parser.add_argument('--force', action='store_true', help='Send it even if nothing has changed since the last e-mail')

    def handle(self, **options):
        if not settings.ACCOUNT_CREATED_EMAILS_SEND_TO:
            raise CommandError('PROJECT_ACCOUNT_CREATED_EMAILS_SEND_TO is not set')

        check = get_google_group_check()
        if not check.has_findings:
            cache.delete(REPORTED_CACHE_KEY)
            logger.info('Google group check found nothing')
            return
        if check.fingerprint == cache.get(REPORTED_CACHE_KEY) and not options['force']:
            logger.info('Google group check found only what it has already reported')
            return

        email_utils.send_email(
            recipient_list=settings.ACCOUNT_CREATED_EMAILS_SEND_TO,
            subject='Kontrola Google skupiny členů',
            html_content=render_to_string('emails/google_group_check.html', {'check': check}),
        )
        cache.set(REPORTED_CACHE_KEY, check.fingerprint, None)
