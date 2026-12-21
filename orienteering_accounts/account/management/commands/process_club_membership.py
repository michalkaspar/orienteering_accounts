from django.core.management import BaseCommand

from orienteering_accounts.account.membership import process_club_membership


class Command(BaseCommand):
    help = 'Once a day: creates the payment periods of the year and sends membership payment e-mails'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Only prints who would get an e-mail today')

    def handle(self, **options):
        emails = process_club_membership(dry_run=options['dry_run'])

        for account, kind in emails:
            self.stdout.write(f'{account.registration_number} {account.full_name_inv}: {kind}')

        self.stdout.write(f'{"Would send" if options["dry_run"] else "Sent"}: {len(emails)}')
