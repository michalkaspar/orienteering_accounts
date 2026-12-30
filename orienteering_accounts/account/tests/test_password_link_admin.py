import re
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.account.models import Account, Permission

NEW_PASSWORD = 'Xk29!hdjq'


class AdminPasswordLinkTestCase(TestCase):

    def setUp(self):
        cache.clear()
        role = baker.make('account.Role')
        role.permissions.add(Permission.objects.get_or_create(code='edit_account', defaults={'name': 'edit_account'})[0])
        self.admin = baker.make('account.Account', role=role)
        self.member = baker.make(
            'account.Account', registration_number='ZLN8001', email='rodic@example.com', email2='matka@example.com',
            role=baker.make('account.Role', name='Člen'),
        )
        self.member.set_password('Stare!heslo1')
        self.member.save()
        self.url = reverse('accounts:password_link_send', args=[self.member.pk])
        self.page = reverse('accounts:password_change', args=[self.member.pk])
        self.detail = reverse('accounts:detail', args=[self.member.pk])
        self.client.force_login(self.admin)

    def test_link_goes_to_the_member_who_sets_the_password(self):
        response = self.client.post(self.url)
        self.assertRedirects(response, self.detail, fetch_redirect_response=False)
        self.assertEqual(mail.outbox[0].to, ['rodic@example.com', 'matka@example.com'])
        html = mail.outbox[0].alternatives[0][0]
        self.assertIn('správce ISu', html)
        self.assertNotIn('přišla nám žádost', html)
        self.member.refresh_from_db()
        self.assertTrue(self.member.check_password('Stare!heslo1'))

        self.client.logout()
        link = re.search(r'https?://[^\s"<>]+/password/[^\s"<>]+/', html).group(0)
        response = self.client.get(link, follow=True)
        self.client.post(response.request['PATH_INFO'], {'new_password1': NEW_PASSWORD, 'new_password2': NEW_PASSWORD})
        self.member.refresh_from_db()
        self.assertTrue(self.member.check_password(NEW_PASSWORD))

    def test_member_cannot_send_a_link(self):
        self.client.force_login(self.member)
        self.assertEqual(self.client.post(self.url).status_code, 403)
        self.assertEqual(len(mail.outbox), 0)

    def test_anonymous_cannot_send_a_link(self):
        self.client.logout()
        self.assertEqual(self.client.post(self.url).status_code, 302)
        self.assertEqual(len(mail.outbox), 0)

    def test_opening_the_address_sends_nothing(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(PASSWORD_LINK_MAX_PER_HOUR=0)
    def test_limits_of_the_public_form_do_not_apply(self):
        self.client.post(self.url)
        self.assertEqual(len(mail.outbox), 1)

    def test_member_without_email(self):
        Account.objects.filter(pk=self.member.pk).update(email=None, email2='')
        self.assertRedirects(self.client.post(self.url), self.page)
        self.assertEqual(len(mail.outbox), 0)
        self.assertNotContains(self.client.get(self.page), self.url)

    def test_failed_send_is_reported(self):
        with mock.patch('orienteering_accounts.core.utils.emails.send_email', side_effect=RuntimeError('smtp down')):
            with self.assertLogs('orienteering_accounts.account.views', level='ERROR'):
                response = self.client.post(self.url, follow=True)
        self.assertContains(response, 'E-mail se nepodařilo odeslat')

    def test_archived_member_is_not_found(self):
        Account.all_objects.filter(pk=self.member.pk).update(is_active=False)
        self.assertEqual(self.client.get(self.page).status_code, 404)
        self.assertEqual(self.client.post(self.url).status_code, 404)
        self.assertEqual(len(mail.outbox), 0)

    def test_page_offers_the_link_and_goes_back_to_the_member(self):
        response = self.client.get(self.page)
        self.assertContains(response, self.url)
        self.assertContains(response, 'rodic@example.com, matka@example.com')
        self.assertContains(response, f'href="{self.detail}"')
