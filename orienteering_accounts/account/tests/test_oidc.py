from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase, override_settings
from django.utils import timezone
from model_bakery import baker
from oauth2_provider.models import Application, RefreshToken

from orienteering_accounts.account.models import Account

REDIRECT_URI = 'https://web.example/cb'
CLIENT_SECRET = 'test-client-secret'


def _make_pem():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()


class OidcTestCase(TestCase):

    @classmethod
    def setUpClass(cls):
        cls._override = override_settings(
            OAUTH2_PROVIDER={
                **settings.OAUTH2_PROVIDER,
                'OIDC_RSA_PRIVATE_KEY': _make_pem(),
                'ALLOWED_REDIRECT_URI_SCHEMES': ['https'],
            },
            OIDC_EMAIL_DOMAIN='clenove.example',
        )
        cls._override.enable()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls._override.disable()

    def setUp(self):
        self.application = Application.objects.create(
            name='WordPress',
            client_type=Application.CLIENT_CONFIDENTIAL,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            algorithm='RS256',
            skip_authorization=True,
            redirect_uris=REDIRECT_URI,
            client_secret=CLIENT_SECRET,
        )
        self.account = baker.make(
            'account.Account',
            registration_number='ZLN8001',
            first_name='Jan',
            last_name='Novák',
            email='rodic@example.com',
            role=baker.make('account.Role', name='Trenér'),
        )

    def _login_flow(self, scope='openid profile email'):
        self.client.force_login(self.account)
        response = self.client.get('/o/authorize/', {
            'response_type': 'code',
            'client_id': self.application.client_id,
            'redirect_uri': REDIRECT_URI,
            'scope': scope,
        })
        self.assertEqual(response.status_code, 302, response.content)
        code = parse_qs(urlparse(response['Location']).query)['code'][0]
        response = self.client.post('/o/token/', {
            'grant_type': 'authorization_code',
            'code': code,
            'redirect_uri': REDIRECT_URI,
            'client_id': self.application.client_id,
            'client_secret': CLIENT_SECRET,
        })
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def _id_claims(self, **kwargs):
        return jwt.decode(self._login_flow(**kwargs)['id_token'], options={'verify_signature': False})

    def _userinfo(self, access_token):
        return self.client.get('/o/userinfo/', HTTP_AUTHORIZATION=f'Bearer {access_token}')

    def test_id_token_carries_identity_and_role(self):
        claims = self._id_claims()
        self.assertEqual(claims['sub'], str(self.account.pk))
        self.assertEqual(claims['preferred_username'], 'ZLN8001')
        self.assertEqual(claims['given_name'], 'Jan')
        self.assertEqual(claims['family_name'], 'Novák')
        self.assertEqual(claims['name'], 'Jan Novák')
        self.assertEqual(claims['role'], 'Trenér')
        self.assertEqual(claims['email'], 'zln8001@clenove.example')

    def test_userinfo_returns_same_claims(self):
        tokens = self._login_flow()
        id_claims = jwt.decode(tokens['id_token'], options={'verify_signature': False})
        response = self._userinfo(tokens['access_token'])
        self.assertEqual(response.status_code, 200)
        info = response.json()
        for claim in ('sub', 'preferred_username', 'given_name', 'family_name', 'name', 'role', 'email'):
            self.assertEqual(info[claim], id_claims[claim], claim)

    def test_real_email_never_leaves_the_is(self):
        tokens = self._login_flow()
        id_claims = jwt.decode(tokens['id_token'], options={'verify_signature': False})
        self.assertNotIn('rodic@example.com', str(id_claims))
        self.assertNotIn('rodic@example.com', self._userinfo(tokens['access_token']).content.decode())

    def test_account_without_role_has_no_role_claim(self):
        self.account.role = None
        self.account.save()
        tokens = self._login_flow()
        self.assertNotIn('role', jwt.decode(tokens['id_token'], options={'verify_signature': False}))
        self.assertNotIn('role', self._userinfo(tokens['access_token']).json())

    def test_openid_scope_alone_gives_only_sub(self):
        tokens = self._login_flow(scope='openid')
        claims = jwt.decode(tokens['id_token'], options={'verify_signature': False})
        info = self._userinfo(tokens['access_token']).json()
        for body in (claims, info):
            self.assertEqual(body['sub'], str(self.account.pk))
            for claim in ('name', 'given_name', 'family_name', 'preferred_username', 'role', 'email'):
                self.assertNotIn(claim, body)

    def test_id_token_is_signed_with_rs256(self):
        header = jwt.get_unverified_header(self._login_flow()['id_token'])
        self.assertEqual(header['alg'], 'RS256')

    def test_discovery_document_is_served(self):
        response = self.client.get('/o/.well-known/openid-configuration')
        self.assertEqual(response.status_code, 200)
        self.assertIn('authorization_endpoint', response.json())

    def test_anonymous_authorize_redirects_to_login(self):
        response = self.client.get('/o/authorize/', {
            'response_type': 'code',
            'client_id': self.application.client_id,
            'redirect_uri': REDIRECT_URI,
            'scope': 'openid',
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response['Location'].startswith('/login/?next='), response['Location'])

    def test_unregistered_redirect_uri_is_rejected(self):
        self.client.force_login(self.account)
        response = self.client.get('/o/authorize/', {
            'response_type': 'code',
            'client_id': self.application.client_id,
            'redirect_uri': 'https://evil.example/cb',
            'scope': 'openid',
        })
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.has_header('Location'))

    def test_deactivated_account_is_sent_back_to_login(self):
        self.client.force_login(self.account)
        self.account.is_active = False
        self.account.save()
        response = self.client.get('/o/authorize/', {
            'response_type': 'code',
            'client_id': self.application.client_id,
            'redirect_uri': REDIRECT_URI,
            'scope': 'openid',
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response['Location'].startswith('/login/'), response['Location'])

    def test_refresh_token_is_refused_after_deactivation(self):
        tokens = self._login_flow()
        self.account.is_active = False
        self.account.save()
        response = self.client.post('/o/token/', {
            'grant_type': 'refresh_token',
            'refresh_token': tokens['refresh_token'],
            'client_id': self.application.client_id,
            'client_secret': CLIENT_SECRET,
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'invalid_grant')

    def test_access_token_is_refused_after_deactivation(self):
        tokens = self._login_flow()
        self.assertEqual(self._userinfo(tokens['access_token']).status_code, 200)
        self.account.is_active = False
        self.account.save()
        self.assertEqual(self._userinfo(tokens['access_token']).status_code, 401)

    def test_code_is_refused_when_the_account_was_deactivated_after_authorization(self):
        self.client.force_login(self.account)
        response = self.client.get('/o/authorize/', {
            'response_type': 'code',
            'client_id': self.application.client_id,
            'redirect_uri': REDIRECT_URI,
            'scope': 'openid profile email',
        })
        code = parse_qs(urlparse(response['Location']).query)['code'][0]
        Account.all_objects.filter(pk=self.account.pk).update(is_active=False)

        response = self.client.post('/o/token/', {
            'grant_type': 'authorization_code',
            'code': code,
            'redirect_uri': REDIRECT_URI,
            'client_id': self.application.client_id,
            'client_secret': CLIENT_SECRET,
        })

        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(response.json()['error'], 'invalid_grant')

    def test_jwks_document_is_served(self):
        response = self.client.get('/o/.well-known/jwks.json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()['keys']), 1)

    def test_endpoints_wordpress_does_not_need_are_not_exposed(self):
        for url in ('/o/revoke_token/', '/o/introspect/', '/o/logout/'):
            self.assertEqual(self.client.get(url).status_code, 404, url)
            self.assertEqual(self.client.post(url).status_code, 404, url)

    def test_password_grant_is_closed(self):
        self.account.set_password('Xk29!hdjq')
        self.account.save()
        application = Application.objects.create(
            name='Password app',
            client_type=Application.CLIENT_CONFIDENTIAL,
            authorization_grant_type=Application.GRANT_PASSWORD,
            algorithm='RS256',
            client_secret=CLIENT_SECRET,
        )
        response = self.client.post('/o/token/', {
            'grant_type': 'password', 'username': 'ZLN8001', 'password': 'Xk29!hdjq',
            'client_id': application.client_id, 'client_secret': CLIENT_SECRET,
        })
        self.assertEqual(response.status_code, 400)
        self.assertNotIn('access_token', response.json())

    def test_management_urls_are_not_exposed(self):
        self.client.force_login(self.account)
        self.assertEqual(self.client.get('/o/applications/').status_code, 404)

    def test_refresh_token_exchange_for_active_account_gives_new_access_token(self):
        tokens = self._login_flow()
        response = self.client.post('/o/token/', {
            'grant_type': 'refresh_token',
            'refresh_token': tokens['refresh_token'],
            'client_id': self.application.client_id,
            'client_secret': CLIENT_SECRET,
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertNotEqual(response.json()['access_token'], tokens['access_token'])

    def _refresh_after(self, days):
        tokens = self._login_flow()
        RefreshToken.objects.update(created=timezone.now() - timedelta(days=days))
        return self.client.post('/o/token/', {
            'grant_type': 'refresh_token',
            'refresh_token': tokens['refresh_token'],
            'client_id': self.application.client_id,
            'client_secret': CLIENT_SECRET,
        })

    def test_refresh_token_older_than_thirty_days_is_refused(self):
        response = self._refresh_after(31)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'invalid_grant')

    def test_refresh_token_younger_than_thirty_days_still_works(self):
        response = self._refresh_after(29)
        self.assertEqual(response.status_code, 200, response.content)

    def test_refresh_token_has_no_age_limit_when_lifetime_is_none(self):
        with override_settings(OAUTH2_PROVIDER={**settings.OAUTH2_PROVIDER, 'REFRESH_TOKEN_EXPIRE_SECONDS': None}):
            response = self._refresh_after(400)
        self.assertEqual(response.status_code, 200, response.content)

    def test_jwks_serves_one_rsa_key(self):
        response = self.client.get('/o/.well-known/jwks.json')
        self.assertEqual(response.status_code, 200)
        keys = response.json()['keys']
        self.assertEqual(len(keys), 1)
        self.assertEqual(keys[0]['kty'], 'RSA')

    def test_authorized_tokens_view_is_not_exposed(self):
        self.client.force_login(self.account)
        self.assertEqual(self.client.get('/o/authorized_tokens/').status_code, 404)

    @override_settings(OIDC_EMAIL_DOMAIN='')
    def test_oidc_email_without_domain_is_a_configuration_error(self):
        with self.assertRaises(ImproperlyConfigured) as raised:
            self.account.oidc_email
        self.assertIn('PROJECT_OIDC_EMAIL_DOMAIN', str(raised.exception))
