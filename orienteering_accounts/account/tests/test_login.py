from django.test import TestCase
from django.urls import reverse
from model_bakery import baker

PASSWORD = 'Xk29!hdjq'


class LoginTestCase(TestCase):
    def setUp(self):
        self.account = baker.make('account.Account', registration_number='ZLN8001')
        self.account.set_password(PASSWORD)
        self.account.save()

    def login(self, number, password=PASSWORD):
        return self.client.post(reverse('login'), {'username': number, 'password': password})

    def assertLoggedIn(self):
        self.assertEqual(int(self.client.session['_auth_user_id']), self.account.pk)

    def test_login_with_exact_registration_number(self):
        self.login('ZLN8001')
        self.assertLoggedIn()

    def test_login_with_lowercase_registration_number(self):
        self.login('zln8001')
        self.assertLoggedIn()

    def test_login_with_mixed_case_and_spaces(self):
        self.login(' Zln8001 ')
        self.assertLoggedIn()

    def test_login_with_wrong_password_fails(self):
        self.login('zln8001', password='wrong')
        self.assertNotIn('_auth_user_id', self.client.session)
