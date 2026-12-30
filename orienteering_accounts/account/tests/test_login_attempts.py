from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from model_bakery import baker

PASSWORD = 'Xk29!hdjq'


@override_settings(LOGIN_MAX_FAILED_ATTEMPTS=3)
class LoginAttemptsTestCase(TestCase):

    def setUp(self):
        cache.clear()
        for number in ('TZL8001', 'TZL8002'):
            account = baker.make('account.Account', registration_number=number)
            account.set_password(PASSWORD)
            account.save()

    def log_in(self, password, number='TZL8001'):
        self.client.logout()
        return self.client.post(reverse('login'), {'username': number, 'password': password}).status_code == 302

    def test_login_stops_after_too_many_wrong_passwords(self):
        for _ in range(3):
            self.assertFalse(self.log_in('spatne'))
        self.assertFalse(self.log_in(PASSWORD))
        self.assertTrue(self.log_in(PASSWORD, 'TZL8002'))
        self.assertTrue(0 < cache.ttl('login-failed:TZL8001') <= 15 * 60)

    def test_right_password_resets_the_counter(self):
        for _ in range(2):
            self.assertFalse(self.log_in('spatne'))
            self.assertFalse(self.log_in('spatne'))
            self.assertTrue(self.log_in(PASSWORD))

    def test_login_works_without_the_cache(self):
        with mock.patch('orienteering_accounts.account.forms.cache') as broken:
            broken.get.side_effect = broken.add.side_effect = broken.delete.side_effect = ConnectionError('redis down')
            self.assertFalse(self.log_in('spatne'))
            self.assertTrue(self.log_in(PASSWORD))
