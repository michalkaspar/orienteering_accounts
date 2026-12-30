import logging

from django.core.exceptions import ValidationError
from django.core.management import BaseCommand, CommandError
from oauth2_provider.generators import generate_client_secret
from oauth2_provider.models import Application

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = 'Creates or updates the OpenID Connect client (e.g. WordPress) and prints its credentials'

    def add_arguments(self, parser):
        parser.add_argument('--name', required=True)
        parser.add_argument('--redirect-uri', required=True)
        parser.add_argument(
            '--rotate-secret', action='store_true',
            help='Replace the client secret of an existing client and print the new one',
        )

    def handle(self, **options):
        name = options['name']
        redirect_uri = options['redirect_uri']

        app = Application.objects.filter(name=name).order_by('pk').first()
        created = app is None
        secret = None

        if created:
            app = Application(
                name=name,
                client_type=Application.CLIENT_CONFIDENTIAL,
                authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
                algorithm=Application.RS256_ALGORITHM,
                skip_authorization=True,
            )
        app.redirect_uris = redirect_uri

        if created or options['rotate_secret']:
            # The library hashes the secret on save, so keep the raw value to print it.
            secret = generate_client_secret()
            app.client_secret = secret

        try:
            app.full_clean()
        except ValidationError as e:
            raise CommandError(f'Invalid client: {e}')
        app.save()

        logger.info(f'OIDC client {name} {"created" if created else "updated"}')

        self.stdout.write(f'Client ID: {app.client_id}')
        if secret:
            self.stdout.write(f'Client secret: {secret}')
