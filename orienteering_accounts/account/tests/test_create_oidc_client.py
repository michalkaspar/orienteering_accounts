import re
from io import StringIO

from django.contrib.auth.hashers import check_password
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from oauth2_provider.models import Application

from orienteering_accounts.account.tests.test_oidc import _make_pem

REDIRECT_URI = 'https://web.example/cb'


@override_settings(OAUTH2_PROVIDER={
    'OIDC_ENABLED': True,
    'OIDC_RSA_PRIVATE_KEY': _make_pem(),
    'ALLOWED_REDIRECT_URI_SCHEMES': ['https'],
})
class CreateOidcClientTest(TestCase):

    def run_command(self, **kwargs):
        out = StringIO()
        call_command('create_oidc_client', stdout=out, **kwargs)
        return out.getvalue()

    def printed_secret(self, output):
        return re.search(r'Client secret: (\S+)', output).group(1)

    def test_creates_confidential_authorization_code_client(self):
        output = self.run_command(name='Web', redirect_uri=REDIRECT_URI)

        app = Application.objects.get(name='Web')
        self.assertEqual(app.client_type, Application.CLIENT_CONFIDENTIAL)
        self.assertEqual(app.authorization_grant_type, Application.GRANT_AUTHORIZATION_CODE)
        self.assertEqual(app.algorithm, 'RS256')
        self.assertTrue(app.skip_authorization)
        self.assertEqual(app.redirect_uris, REDIRECT_URI)
        self.assertIn(app.client_id, output)

    def test_printed_secret_authenticates_the_client(self):
        output = self.run_command(name='Web', redirect_uri=REDIRECT_URI)

        app = Application.objects.get(name='Web')
        self.assertTrue(check_password(self.printed_secret(output), app.client_secret))

    def test_second_run_updates_redirect_uri_and_keeps_secret(self):
        self.run_command(name='Web', redirect_uri=REDIRECT_URI)
        before = Application.objects.get(name='Web')

        output = self.run_command(name='Web', redirect_uri='https://web.example/new')

        after = Application.objects.get(name='Web')
        self.assertEqual(Application.objects.count(), 1)
        self.assertEqual(after.redirect_uris, 'https://web.example/new')
        self.assertEqual(after.client_secret, before.client_secret)
        self.assertIn(after.client_id, output)
        self.assertNotIn('Client secret', output)

    def test_rotate_secret_replaces_and_prints_new_secret(self):
        first = self.run_command(name='Web', redirect_uri=REDIRECT_URI)

        output = self.run_command(name='Web', redirect_uri=REDIRECT_URI, rotate_secret=True)

        app = Application.objects.get(name='Web')
        new_secret = self.printed_secret(output)
        self.assertNotEqual(new_secret, self.printed_secret(first))
        self.assertTrue(check_password(new_secret, app.client_secret))

    def test_non_https_redirect_uri_is_refused(self):
        with self.assertRaises(CommandError):
            self.run_command(name='Web', redirect_uri='http://web.example/cb')

        self.assertFalse(Application.objects.exists())
