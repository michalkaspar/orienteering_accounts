import importlib
import pickle
import re
from decimal import Decimal

from django.test import Client, TestCase, override_settings
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.account.models import Transaction


class LogoutTestCase(TestCase):

    def test_navbar_logs_out_with_post(self):
        self.client.force_login(baker.make('account.Account', is_superuser=True))

        page = self.client.get(reverse('changelog'), follow=True).content.decode()
        self.assertIn(f'<form method="post" action="{reverse("logout")}">', page)

        self.assertRedirects(self.client.post(reverse('logout')), reverse('login'))
        self.assertNotIn('_auth_user_id', self.client.session)


class TransactionDeleteTestCase(TestCase):

    def test_confirmation_has_no_edit_fields_and_deletes(self):
        self.client.force_login(baker.make('account.Account', is_superuser=True))
        transaction = baker.make(
            'account.Transaction', account=baker.make('account.Account', email=None), amount=Decimal('0')
        )
        url = reverse('accounts:transaction_delete', args=[transaction.pk])

        self.assertNotContains(self.client.get(url), 'name="amount"')
        self.client.post(url)
        self.assertFalse(Transaction.objects.filter(pk=transaction.pk).exists())


class LoginBehindHttpsProxyTestCase(TestCase):
    """The proxy talks to Django over HTTP, but the browser sends an https:// Origin."""

    def _login_status(self):
        client = Client(enforce_csrf_checks=True)
        headers = {'HTTP_HOST': 'is.example.cz', 'HTTP_ORIGIN': 'https://is.example.cz'}
        page = client.get(reverse('login'), **headers).content.decode()
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page).group(1)
        return client.post(reverse('login'), {'csrfmiddlewaretoken': token}, **headers).status_code

    @override_settings(ALLOWED_HOSTS=['is.example.cz'], CSRF_TRUSTED_ORIGINS=['https://is.example.cz'])
    def test_trusted_origin(self):
        self.assertEqual(self._login_status(), 200)

    @override_settings(ALLOWED_HOSTS=['is.example.cz'], CSRF_TRUSTED_ORIGINS=[])
    def test_missing_trusted_origin(self):
        self.assertEqual(self._login_status(), 403)


class OldCacheTestCase(TestCase):

    def test_datetime_cached_by_django_3_2_is_readable(self):
        # Django 3.2 used pytz.utc in timezone.now(), and the pickle in Redis refers to it.
        utc = importlib.import_module('pytz').utc
        self.assertEqual(pickle.loads(b'cpytz\n_UTC\n(tR.'), utc)
