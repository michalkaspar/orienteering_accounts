from django.test import TestCase
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.account.models import Permission


class AccessTestCase(TestCase):

    def setUp(self):
        self.member = baker.make('account.Account', role=baker.make('account.Role', name='Člen'))
        self.no_role = baker.make('account.Account', role=None)
        self.other = baker.make('account.Account')

    def _account_with_perm(self, code):
        role = baker.make('account.Role')
        role.permissions.add(Permission.objects.get_or_create(code=code, defaults={'name': code})[0])
        return baker.make('account.Account', role=role)

    def test_member_cannot_open_password_set_view_of_other_account(self):
        self.client.force_login(self.member)
        response = self.client.get(reverse('accounts:password_change', args=[self.other.pk]))
        self.assertEqual(response.status_code, 403)

    def test_member_cannot_post_password_for_other_account(self):
        self.client.force_login(self.member)
        self.client.post(reverse('accounts:password_change', args=[self.other.pk]),
                         {'new_password1': 'Xk29!hdjq', 'new_password2': 'Xk29!hdjq'})
        self.other.refresh_from_db()
        self.assertFalse(self.other.check_password('Xk29!hdjq'))

    def test_account_with_edit_account_can_open_password_set_view(self):
        self.client.force_login(self._account_with_perm('edit_account'))
        response = self.client.get(reverse('accounts:password_change', args=[self.other.pk]))
        self.assertEqual(response.status_code, 200)

    def test_member_gets_403_on_event_views(self):
        event = baker.make('event.Event')
        self.client.force_login(self.member)
        for url in [reverse('events:list'), reverse('events:detail', args=[event.pk]),
                    reverse('events:entries', args=[event.pk])]:
            self.assertEqual(self.client.get(url).status_code, 403, url)

    def test_anonymous_is_redirected_from_settings(self):
        response = self.client.get(reverse('settings_detail'))
        self.assertRedirects(response, '/login/?next=/settings/', fetch_redirect_response=False)

    def test_member_gets_403_on_settings(self):
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(reverse('settings_detail')).status_code, 403)

    def test_account_without_role_has_no_permissions_and_does_not_crash(self):
        self.assertFalse(self.no_role.ifperm('view_account'))
        self.client.force_login(self.no_role)
        self.assertEqual(self.client.get(reverse('accounts:list')).status_code, 403)

    def test_member_lands_on_own_transactions_after_login(self):
        self.member.set_password('Xk29!hdjq')
        self.member.save()
        response = self.client.post(reverse('login'), {'username': self.member.registration_number,
                                                       'password': 'Xk29!hdjq'})
        self.assertRedirects(response, reverse('accounts:transactions', args=[self.member.key]),
                             fetch_redirect_response=False)

    def test_login_honours_next_parameter_for_member(self):
        self.member.set_password('Xk29!hdjq')
        self.member.save()
        response = self.client.post(reverse('login') + '?next=/privacy-policy/',
                                    {'username': self.member.registration_number,
                                     'password': 'Xk29!hdjq'})
        self.assertRedirects(response, '/privacy-policy/', fetch_redirect_response=False)

    def test_admin_route_does_not_exist(self):
        self.client.force_login(self.member)
        self.assertEqual(self.client.get('/admin/').status_code, 404)

    def test_account_without_role_logs_in_and_lands_on_its_transactions(self):
        self.no_role.set_password('Xk29!hdjq')
        self.no_role.save()
        response = self.client.post('/login/', {
            'username': self.no_role.registration_number, 'password': 'Xk29!hdjq',
        })
        self.assertRedirects(
            response, reverse('accounts:transactions', args=[self.no_role.key]), fetch_redirect_response=False,
        )
