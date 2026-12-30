from django.conf import settings
from django.test import SimpleTestCase, override_settings

from orienteering_accounts.account.checks import check_oidc_settings


def _settings(**oauth2_overrides):
    return {**settings.OAUTH2_PROVIDER, 'OIDC_RSA_PRIVATE_KEY': 'key', 'OIDC_ISS_ENDPOINT': 'https://is.example', **oauth2_overrides}


class OidcSettingsCheckTestCase(SimpleTestCase):

    @override_settings(OAUTH2_PROVIDER=_settings(), OIDC_EMAIL_DOMAIN='clenove.example')
    def test_no_warning_when_everything_is_set(self):
        self.assertEqual(check_oidc_settings(None), [])

    @override_settings(OAUTH2_PROVIDER=_settings(OIDC_RSA_PRIVATE_KEY=''), OIDC_EMAIL_DOMAIN='clenove.example')
    def test_empty_private_key_warns(self):
        warnings = check_oidc_settings(None)
        self.assertEqual([w.id for w in warnings], ['account.W001'])
        self.assertIn('PROJECT_OIDC_RSA_PRIVATE_KEY', warnings[0].hint)

    @override_settings(OAUTH2_PROVIDER=_settings(OIDC_ISS_ENDPOINT=''), OIDC_EMAIL_DOMAIN='clenove.example')
    def test_empty_issuer_warns(self):
        warnings = check_oidc_settings(None)
        self.assertEqual([w.id for w in warnings], ['account.W002'])
        self.assertIn('PROJECT_OIDC_ISS_ENDPOINT', warnings[0].hint)

    @override_settings(OAUTH2_PROVIDER=_settings(), OIDC_EMAIL_DOMAIN='')
    def test_empty_email_domain_warns(self):
        warnings = check_oidc_settings(None)
        self.assertEqual([w.id for w in warnings], ['account.W003'])
        self.assertIn('PROJECT_OIDC_EMAIL_DOMAIN', warnings[0].hint)
