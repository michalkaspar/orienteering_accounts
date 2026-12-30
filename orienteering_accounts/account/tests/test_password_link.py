import re

from datetime import timedelta
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from model_bakery import baker
from oauth2_provider.models import AccessToken, Application, Grant, IDToken, RefreshToken

from orienteering_accounts.account import login_code
from orienteering_accounts.account.models import Account, Permission

NEW_PASSWORD = 'Xk29!hdjq'


class PasswordLinkTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.account = baker.make(
            'account.Account', registration_number='ZLN8001', email='rodic@example.com', email2='',
        )
        self.account.set_unusable_password()
        self.account.save()

    def tearDown(self):
        cache.clear()

    def request_link(self, number='ZLN8001'):
        return self.client.post(reverse('password_reset'), {'registration_number': number})

    def link_from_mail(self, message=None):
        message = message or mail.outbox[-1]
        match = re.search(r'https?://[^\s"<>]+/password/[^\s"<>]+/', message.alternatives[0][0])
        return match.group(0)

    def test_request_sends_link_to_account_email(self):
        self.client.post(reverse('password_reset'), {'registration_number': 'ZLN8001'})
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['rodic@example.com'])
        self.assertIn('ZLN8001', mail.outbox[0].body)

    def test_plain_text_body_contains_the_link(self):
        self.request_link()
        self.assertIn(self.link_from_mail(), mail.outbox[0].body)

    def test_link_stops_working_when_an_address_of_the_account_changes(self):
        for field in ('email', 'email2'):
            with self.subTest(field=field):
                mail.outbox.clear()
                cache.clear()
                self.request_link()
                link = self.link_from_mail()

                setattr(self.account, field, 'novy@example.com')
                self.account.save()

                response = self.client.get(link, follow=True)
                self.assertFalse(response.context['validlink'])

    def test_link_still_works_when_nothing_about_the_account_changed(self):
        self.request_link()

        response = self.client.get(self.link_from_mail(), follow=True)

        self.assertTrue(response.context['validlink'])

    def test_cache_failure_gets_the_same_response_as_an_unknown_number(self):
        unknown = self.request_link('XXX0000')

        with mock.patch('orienteering_accounts.account.forms.cache.add', side_effect=ConnectionError('redis down')):
            known = self.request_link()

        self.assertEqual((known.status_code, known.url), (unknown.status_code, unknown.url))
        self.assertEqual(len(mail.outbox), 0)

    def test_cache_failure_while_giving_counters_back_does_not_fail(self):
        with mock.patch(
            'orienteering_accounts.account.models.Account.send_password_link_email', side_effect=Exception('smtp down'),
        ), mock.patch('orienteering_accounts.account.forms.cache.decr', side_effect=ConnectionError('redis down')):
            response = self.request_link()

        self.assertEqual(response.status_code, 302)

    def test_link_goes_to_both_addresses(self):
        self.account.email2 = 'matka@example.com'
        self.account.save()
        self.request_link()
        self.assertEqual(mail.outbox[0].to, ['rodic@example.com', 'matka@example.com'])

    def test_lowercase_and_padded_number_is_accepted(self):
        self.request_link(' zln8001 ')
        self.assertEqual(len(mail.outbox), 1)

    def test_unknown_number_gets_identical_response(self):
        known = self.client.post(reverse('password_reset'), {'registration_number': 'ZLN8001'})
        unknown = self.client.post(reverse('password_reset'), {'registration_number': 'XXX0000'})
        self.assertEqual((known.status_code, known.url), (unknown.status_code, unknown.url))
        self.assertEqual(known.url, reverse('password_reset_done'))
        self.assertEqual(len(mail.outbox), 1)

    def test_account_without_email_gets_no_mail(self):
        Account.objects.filter(pk=self.account.pk).update(email=None)
        response = self.request_link()
        self.assertEqual(response.url, reverse('password_reset_done'))
        self.assertEqual(len(mail.outbox), 0)

    def test_inactive_account_gets_no_mail(self):
        Account.all_objects.filter(pk=self.account.pk).update(is_active=False)
        response = self.request_link()
        self.assertEqual(response.url, reverse('password_reset_done'))
        self.assertEqual(len(mail.outbox), 0)

    def test_skip_list_does_not_suppress_the_mail(self):
        with override_settings(EMAIL_SKIP_REGISTRATION_NUMBERS=['ZLN8001']):
            self.request_link()
        self.assertEqual(len(mail.outbox), 1)

    def test_fourth_request_within_hour_sends_nothing(self):
        responses = [self.request_link() for _ in range(4)]
        self.assertEqual(len(mail.outbox), 3)
        self.assertEqual({(r.status_code, r.url) for r in responses}, {(302, reverse('password_reset_done'))})

    def test_account_without_usable_password_can_set_one(self):
        self.request_link()
        response = self.client.get(self.link_from_mail(), follow=True)
        self.assertTrue(response.context['validlink'])
        response = self.client.post(response.request['PATH_INFO'], {
            'new_password1': NEW_PASSWORD, 'new_password2': NEW_PASSWORD,
        })
        self.assertRedirects(response, reverse('login'))
        self.account.refresh_from_db()
        self.assertTrue(self.account.check_password(NEW_PASSWORD))

    def test_success_message_shown_on_login(self):
        self.request_link()
        response = self.client.get(self.link_from_mail(), follow=True)
        response = self.client.post(response.request['PATH_INFO'], {
            'new_password1': NEW_PASSWORD, 'new_password2': NEW_PASSWORD,
        }, follow=True)
        self.assertEqual(len(response.context['messages']), 1)

    def test_weak_password_is_rejected(self):
        self.request_link()
        response = self.client.get(self.link_from_mail(), follow=True)
        response = self.client.post(response.request['PATH_INFO'], {
            'new_password1': '12345678', 'new_password2': '12345678',
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['form'].errors)
        self.account.refresh_from_db()
        self.assertFalse(self.account.has_usable_password())

    def test_link_cannot_be_used_twice(self):
        self.request_link()
        link = self.link_from_mail()
        response = self.client.get(link, follow=True)
        self.client.post(response.request['PATH_INFO'], {
            'new_password1': NEW_PASSWORD, 'new_password2': NEW_PASSWORD,
        })
        second = self.client.get(link, follow=True)
        self.assertFalse(second.context['validlink'])

    def test_link_is_bound_to_one_of_two_accounts_sharing_an_email(self):
        sibling = baker.make('account.Account', registration_number='ZLN8002', email='rodic@example.com', email2='')
        sibling.set_unusable_password()
        sibling.save()
        self.request_link()
        link = self.link_from_mail()
        parts = link.rstrip('/').split('/')
        parts[-2] = urlsafe_base64_encode(force_bytes(sibling.pk))
        response = self.client.get('/'.join(parts) + '/', follow=True)
        self.assertFalse(response.context['validlink'])
        response = self.client.post(response.request['PATH_INFO'], {
            'new_password1': NEW_PASSWORD, 'new_password2': NEW_PASSWORD,
        })
        sibling.refresh_from_db()
        self.assertFalse(sibling.has_usable_password())

    def test_login_page_links_to_password_request(self):
        response = self.client.get(reverse('login'))
        self.assertContains(response, reverse('password_reset'))
        self.assertContains(response, 'Nastavit / zapomenuté heslo')

    @override_settings(PROJECT_DOMAIN='is.example', ALLOWED_HOSTS=['evil.example', 'is.example'])
    def test_link_uses_configured_domain_not_request_host(self):
        self.client.post(reverse('password_reset'), {'registration_number': 'ZLN8001'}, HTTP_HOST='evil.example')
        self.assertEqual(len(mail.outbox), 1)
        link = self.link_from_mail()
        self.assertTrue(link.startswith('https://is.example/password/'), link)
        self.assertNotIn('evil.example', mail.outbox[0].alternatives[0][0])
        self.assertNotIn('evil.example', mail.outbox[0].body)

    @override_settings(PROJECT_DOMAIN='')
    def test_link_falls_back_to_request_host_without_configured_domain(self):
        self.request_link()
        self.assertTrue(self.link_from_mail().startswith('http://testserver/password/'))

    @override_settings(PASSWORD_LINK_MAX_PER_HOUR=100)
    def test_seventh_request_in_a_day_sends_nothing(self):
        responses = [self.request_link() for _ in range(7)]
        self.assertEqual(len(mail.outbox), 6)
        self.assertEqual({(r.status_code, r.url) for r in responses}, {(302, reverse('password_reset_done'))})

    @override_settings(PASSWORD_LINK_GLOBAL_MAX_PER_HOUR=2)
    def test_global_hourly_cap_applies_across_numbers(self):
        for number in ('ZLN8002', 'ZLN8003'):
            baker.make('account.Account', registration_number=number, email=f'{number}@example.com', email2='')
        responses = [self.request_link(number) for number in ('ZLN8001', 'ZLN8002', 'ZLN8003')]
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual({(r.status_code, r.url) for r in responses}, {(302, reverse('password_reset_done'))})

    @override_settings(PASSWORD_LINK_MAX_PER_HOUR=3, PASSWORD_LINK_GLOBAL_MAX_PER_HOUR=5)
    def test_refused_requests_do_not_use_up_the_global_cap(self):
        for number in ('ZLN8002', 'ZLN8003'):
            baker.make('account.Account', registration_number=number, email=f'{number}@example.com', email2='')
        for _ in range(20):
            self.request_link('ZLN8001')
        self.assertEqual(len(mail.outbox), 3)
        self.request_link('ZLN8002')
        self.request_link('ZLN8003')
        self.assertEqual(len(mail.outbox), 5)

    @override_settings(PASSWORD_LINK_MAX_PER_HOUR=1, PASSWORD_LINK_MAX_PER_DAY=6)
    def test_requests_refused_by_the_hourly_limit_do_not_use_up_the_daily_one(self):
        for _ in range(10):
            self.request_link()
        self.assertEqual(len(mail.outbox), 1)
        cache.delete('password-link:ZLN8001')
        self.request_link()
        self.assertEqual(len(mail.outbox), 2)

    @override_settings(PASSWORD_LINK_MAX_PER_HOUR=100, PASSWORD_LINK_MAX_PER_DAY=2, PASSWORD_LINK_GLOBAL_MAX_PER_HOUR=5)
    def test_requests_refused_by_the_daily_limit_do_not_use_up_the_global_cap(self):
        for _ in range(10):
            self.request_link()
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(cache.get('password-link-global'), 2)

    def test_mail_failure_gives_same_response_as_unknown_number(self):
        unknown = self.request_link('XXX0000')
        with mock.patch('orienteering_accounts.core.utils.emails.send_email', side_effect=RuntimeError('smtp down')):
            with self.assertLogs('orienteering_accounts.account.forms', level='ERROR'):
                known = self.request_link()
        self.assertEqual((known.status_code, known.url), (unknown.status_code, unknown.url))

    def test_counter_expiring_before_the_increment_does_not_fail(self):
        real_add = cache.add
        calls = []

        def add_then_expire(key, value, timeout=None):
            result = real_add(key, value, timeout)
            if not calls:
                cache.delete(key)
            calls.append(key)
            return result

        with mock.patch.object(cache, 'add', side_effect=add_then_expire):
            response = self.request_link()
        self.assertRedirects(response, reverse('password_reset_done'))
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(PASSWORD_LINK_MAX_PER_HOUR=1)
    def test_failed_send_does_not_use_up_the_limits(self):
        with mock.patch('orienteering_accounts.core.utils.emails.send_email', side_effect=RuntimeError('smtp down')):
            with self.assertLogs('orienteering_accounts.account.forms', level='ERROR'):
                self.request_link()
        self.assertEqual(len(mail.outbox), 0)
        self.request_link()
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(PASSWORD_RESET_TIMEOUT=5 * 24 * 60 * 60)
    def test_validity_in_page_and_mail_follows_the_setting(self):
        self.request_link()
        self.assertIn('5 dnů', mail.outbox[0].alternatives[0][0])
        self.assertNotIn('3 dny', mail.outbox[0].alternatives[0][0])
        page = self.client.get(reverse('password_reset_done'))
        self.assertContains(page, '5 dnů')
        self.assertNotContains(page, '3 dny')

    def test_validity_defaults_to_three_days(self):
        self.request_link()
        self.assertIn('3 dny', mail.outbox[0].alternatives[0][0])
        self.assertContains(self.client.get(reverse('password_reset_done')), '3 dny')

    def test_link_issued_before_deactivation_is_rejected(self):
        self.request_link()
        link = self.link_from_mail()
        Account.all_objects.filter(pk=self.account.pk).update(is_active=False)
        response = self.client.get(link, follow=True)
        self.assertFalse(response.context['validlink'])

    def _make_tokens(self, account, suffix):
        application = Application.objects.get_or_create(
            name='WordPress', client_type=Application.CLIENT_CONFIDENTIAL,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
        )[0]
        expires = timezone.now() + timedelta(hours=1)
        id_token = IDToken.objects.create(user=account, application=application, expires=expires)
        access = AccessToken.objects.create(
            user=account, application=application, token=f'access-{suffix}', expires=expires, id_token=id_token,
        )
        RefreshToken.objects.create(user=account, application=application, token=f'refresh-{suffix}', access_token=access)
        Grant.objects.create(
            user=account, application=application, code=f'code-{suffix}', expires=expires,
            redirect_uri='https://web.example/cb',
        )

    def test_setting_a_password_deletes_only_that_accounts_tokens(self):
        other = baker.make('account.Account', registration_number='ZLN8002', email='jiny@example.com', email2='')
        self._make_tokens(self.account, 'mine')
        self._make_tokens(other, 'other')
        self.request_link()
        response = self.client.get(self.link_from_mail(), follow=True)
        self.client.post(response.request['PATH_INFO'], {
            'new_password1': NEW_PASSWORD, 'new_password2': NEW_PASSWORD,
        })
        self.assertFalse(AccessToken.objects.filter(user=self.account).exists())
        self.assertFalse(RefreshToken.objects.filter(user=self.account).exists())
        self.assertFalse(IDToken.objects.filter(user=self.account).exists())
        self.assertFalse(Grant.objects.filter(user=self.account).exists())
        self.assertTrue(AccessToken.objects.filter(user=other).exists())
        self.assertTrue(RefreshToken.objects.filter(user=other).exists())
        self.assertTrue(IDToken.objects.filter(user=other).exists())
        self.assertTrue(Grant.objects.filter(user=other).exists())

    def test_rejected_password_keeps_tokens(self):
        self._make_tokens(self.account, 'mine')
        self.request_link()
        response = self.client.get(self.link_from_mail(), follow=True)
        self.client.post(response.request['PATH_INFO'], {'new_password1': '12345678', 'new_password2': '12345678'})
        self.assertTrue(RefreshToken.objects.filter(user=self.account).exists())

    def test_administrator_setting_a_password_deletes_only_that_members_tokens(self):
        role = baker.make('account.Role')
        role.permissions.add(Permission.objects.get_or_create(code='edit_account', defaults={'name': 'edit_account'})[0])
        admin = baker.make('account.Account', role=role)
        self._make_tokens(self.account, 'member')
        self._make_tokens(admin, 'admin')
        self.client.force_login(admin)
        response = self.client.post(reverse('accounts:password_change', args=[self.account.pk]), {
            'new_password1': NEW_PASSWORD, 'new_password2': NEW_PASSWORD,
        })
        self.assertEqual(response.status_code, 302)
        self.account.refresh_from_db()
        self.assertTrue(self.account.check_password(NEW_PASSWORD))
        for model in (AccessToken, RefreshToken, IDToken, Grant):
            self.assertFalse(model.objects.filter(user=self.account).exists(), model)
            self.assertTrue(model.objects.filter(user=admin).exists(), model)

    def test_setting_a_password_through_the_link_discards_the_code(self):
        login_code.issue_code(self.account.pk)
        self.request_link()
        response = self.client.get(self.link_from_mail(), follow=True)
        self.client.post(response.request['PATH_INFO'], {
            'new_password1': NEW_PASSWORD, 'new_password2': NEW_PASSWORD,
        })
        self.assertEqual(login_code.check_code(self.account.pk, '0042'), login_code.CodeResult.INVALID)

    def test_administrator_setting_a_password_discards_the_code(self):
        role = baker.make('account.Role')
        role.permissions.add(Permission.objects.get_or_create(code='edit_account', defaults={'name': 'edit_account'})[0])
        self.client.force_login(baker.make('account.Account', role=role))
        login_code.issue_code(self.account.pk)
        self.client.post(reverse('accounts:password_change', args=[self.account.pk]), {
            'new_password1': NEW_PASSWORD, 'new_password2': NEW_PASSWORD,
        })
        self.assertEqual(login_code.check_code(self.account.pk, '0042'), login_code.CodeResult.INVALID)
