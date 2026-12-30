from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.account import login_code
from orienteering_accounts.account.models import Account

PASSWORD = 'Xk29!hdjq'


class LoginCodeTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.role = baker.make('account.Role', requires_email_2fa=True)
        self.account = baker.make(
            'account.Account', registration_number='ZLN8001', email='clen@example.com',
            email2='druhy@example.com', role=self.role,
        )
        self.account.set_password(PASSWORD)
        self.account.save()

    def tearDown(self):
        cache.clear()

    def enter_password(self, next_url=None, code='0042'):
        url = reverse('login') + (f'?next={next_url}' if next_url else '')
        with mock.patch('orienteering_accounts.account.login_code.generate_code', return_value=code):
            return self.client.post(url, {'username': 'ZLN8001', 'password': PASSWORD})

    def enter_code(self, code, **extra):
        return self.client.post(reverse('login_code'), {'code': code, **extra})

    def logged_in(self):
        return '_auth_user_id' in self.client.session

    def test_role_without_switch_logs_in_with_password_only(self):
        self.role.requires_email_2fa = False
        self.role.save()
        self.enter_password()
        self.assertTrue(self.logged_in())
        self.assertEqual(len(mail.outbox), 0)

    def test_account_without_role_logs_in_with_password_only(self):
        Account.objects.filter(pk=self.account.pk).update(role=None)
        self.enter_password()
        self.assertTrue(self.logged_in())
        self.assertEqual(len(mail.outbox), 0)

    def test_password_alone_does_not_log_in_and_sends_the_code_to_email_only(self):
        response = self.enter_password()
        self.assertRedirects(response, reverse('login_code'))
        self.assertFalse(self.logged_in())
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['clen@example.com'])
        self.assertEqual(mail.outbox[0].cc + mail.outbox[0].bcc, [])
        self.assertIn('0042', mail.outbox[0].body)

    def test_code_page_shows_the_masked_address(self):
        self.enter_password()
        self.assertContains(self.client.get(reverse('login_code')), 'c***@example.com')

    def test_right_code_logs_in(self):
        self.enter_password()
        response = self.enter_code('0042')
        self.assertTrue(self.logged_in())
        self.assertRedirects(response, reverse('accounts:transactions', args=[self.account.key]))
        self.assertNotIn('login_code_pending', self.client.session)

    def test_code_with_spaces_around_is_accepted(self):
        self.enter_password()
        self.enter_code(' 0042 ')
        self.assertTrue(self.logged_in())

    def test_next_url_survives_the_code_step(self):
        self.enter_password(next_url='/o/authorize/?client_id=x')
        self.assertRedirects(
            self.enter_code('0042'), '/o/authorize/?client_id=x', fetch_redirect_response=False,
        )

    def test_external_next_url_is_dropped(self):
        self.enter_password(next_url='https://evil.example/')
        self.assertRedirects(
            self.enter_code('0042'), reverse('accounts:transactions', args=[self.account.key]),
        )

    def test_oidc_authorize_is_not_reachable_between_password_and_code(self):
        self.enter_password()
        response = self.client.get('/o/authorize/?client_id=x&response_type=code')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login/', response['Location'])

    def test_wrong_code_shows_remaining_attempts(self):
        self.enter_password()
        response = self.enter_code('9999')
        self.assertContains(response, 'Zbývá pokusů: 2.')
        self.assertFalse(self.logged_in())

    def test_third_wrong_code_sends_back_to_password(self):
        self.enter_password()
        for _ in range(2):
            self.enter_code('9999')
        response = self.client.post(reverse('login_code'), {'code': '9999'}, follow=True)
        self.assertRedirects(response, reverse('login'))
        self.assertContains(response, 'Kód už neplatí.')
        self.enter_code('0042')
        self.assertFalse(self.logged_in())
        self.assertNotIn('login_code_pending', self.client.session)

    def test_malformed_code_is_a_form_error_and_uses_no_attempt(self):
        self.enter_password()
        for bad in ('abcd', '12', '12345'):
            self.assertEqual(self.enter_code(bad).status_code, 200)
        self.assertEqual(login_code.attempts_left(self.account.pk), 3)

    def test_expired_code_sends_back_to_password(self):
        self.enter_password()
        login_code.discard_code(self.account.pk)
        self.assertRedirects(self.enter_code('0042'), reverse('login'))
        self.assertFalse(self.logged_in())

    def test_code_cannot_be_used_twice(self):
        self.enter_password()
        self.enter_code('0042')
        self.client.logout()
        self.enter_code('0042')
        self.assertFalse(self.logged_in())

    def test_send_again_sends_a_new_code_and_kills_the_old_one(self):
        self.enter_password(code='0042')
        with mock.patch('orienteering_accounts.account.login_code.generate_code', return_value='7777'):
            response = self.client.post(reverse('login_code'), {'resend': '1'}, follow=True)
        self.assertContains(response, 'Poslali jsme ti nový kód.')
        self.assertEqual(len(mail.outbox), 2)
        self.assertIn('7777', mail.outbox[1].body)
        self.enter_code('0042')
        self.assertFalse(self.logged_in())
        self.enter_code('7777')
        self.assertTrue(self.logged_in())

    def test_sixth_code_in_an_hour_is_refused(self):
        for _ in range(5):
            self.enter_password()
        response = self.enter_password()
        self.assertContains(response, 'Příliš mnoho kódů')
        self.assertEqual(len(mail.outbox), 5)

    def test_send_again_counts_toward_the_hourly_limit(self):
        self.enter_password()
        for _ in range(4):
            self.client.post(reverse('login_code'), {'resend': '1'})
        response = self.client.post(reverse('login_code'), {'resend': '1'}, follow=True)
        self.assertContains(response, 'Příliš mnoho kódů')
        self.assertEqual(len(mail.outbox), 5)

    def test_account_without_email_is_refused(self):
        for empty in (None, ''):
            with self.subTest(email=empty):
                Account.objects.filter(pk=self.account.pk).update(email=empty)
                response = self.enter_password()
                self.assertContains(response, 'Ozvi se správci klubu.')
                self.assertFalse(self.logged_in())
                self.assertEqual(len(mail.outbox), 0)

    def test_wrong_password_never_reaches_the_code_step(self):
        self.client.post(reverse('login'), {'username': 'ZLN8001', 'password': 'spatne'})
        self.assertEqual(len(mail.outbox), 0)
        self.assertNotIn('login_code_pending', self.client.session)

    def test_failed_send_does_not_log_in(self):
        with mock.patch(
            'orienteering_accounts.account.models.email_utils.send_email', side_effect=OSError('smtp down'),
        ):
            response = self.enter_password()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'nepodařilo odeslat')
        self.assertFalse(self.logged_in())
        self.assertNotIn('login_code_pending', self.client.session)

    def test_cache_failure_while_issuing_does_not_log_in(self):
        with mock.patch(
            'orienteering_accounts.account.login_code.cache.add', side_effect=ConnectionError('redis down'),
        ):
            response = self.enter_password()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.logged_in())

    def test_cache_failure_while_checking_does_not_log_in(self):
        self.enter_password()
        with mock.patch(
            'orienteering_accounts.account.login_code.cache.get', side_effect=ConnectionError('redis down'),
        ):
            response = self.enter_code('0042')
        self.assertLess(response.status_code, 500)
        self.assertFalse(self.logged_in())

    def test_code_page_without_pending_login_goes_to_login(self):
        self.assertRedirects(self.client.get(reverse('login_code')), reverse('login'))
        self.assertRedirects(self.enter_code('0042'), reverse('login'))

    def test_account_deactivated_before_the_code_is_not_logged_in(self):
        self.enter_password()
        Account.all_objects.filter(pk=self.account.pk).update(is_active=False)
        self.enter_code('0042')
        self.assertFalse(self.logged_in())

    def test_account_that_lost_its_email_before_the_code_is_not_logged_in(self):
        self.enter_password()
        Account.objects.filter(pk=self.account.pk).update(email=None)
        self.enter_code('0042')
        self.assertFalse(self.logged_in())

    def test_email_explains_what_to_do_when_not_logging_in(self):
        self.enter_password()
        self.assertIn('10 minut', mail.outbox[0].body)
        self.assertIn('změň si heslo', mail.outbox[0].body)
        self.assertIn('/password/', mail.outbox[0].body)
        self.assertEqual(mail.outbox[0].subject, f'Kód pro přihlášení do IS - {self.account.full_name} ZLN8001')

    def test_skip_list_does_not_suppress_the_code(self):
        with override_settings(EMAIL_SKIP_REGISTRATION_NUMBERS=['ZLN8001']):
            self.enter_password()
        self.assertEqual(len(mail.outbox), 1)

    def test_password_change_kills_a_pending_login(self):
        self.enter_password()
        self.account.set_password('Jine-heslo-77!')
        self.account.save()
        for response in (self.enter_code('0042'), self.enter_code('', resend='1')):
            self.assertRedirects(response, reverse('login'))
        self.assertFalse(self.logged_in())
        self.assertEqual(len(mail.outbox), 1)

    def test_pending_login_expires(self):
        self.enter_password()
        session = self.client.session
        pending = session['login_code_pending']
        pending['created'] -= 1801
        session['login_code_pending'] = pending
        session.save()
        self.assertRedirects(self.enter_code('0042'), reverse('login'))
        self.assertFalse(self.logged_in())

    def test_next_that_looks_like_a_url_name_is_used_as_a_path(self):
        self.enter_password(next_url='logout')
        response = self.enter_code('0042')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], 'logout')

    def test_code_page_is_not_cached(self):
        self.enter_password()
        response = self.client.get(reverse('login_code'))
        self.assertEqual(response.status_code, 200)
        self.assertRegex(response['Cache-Control'], r'no-store|no-cache')
