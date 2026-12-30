import re

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from model_bakery import baker

from orienteering_accounts.account.models import Account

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
