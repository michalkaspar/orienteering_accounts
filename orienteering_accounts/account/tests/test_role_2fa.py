from django.test import TestCase
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.account.models import Permission


class RoleTwoFactorSwitchTestCase(TestCase):

    def setUp(self):
        editor_role = baker.make('account.Role')
        for code in ('change_role', 'add_role'):
            editor_role.permissions.add(Permission.objects.get_or_create(code=code, defaults={'name': code})[0])
        self.client.force_login(baker.make('account.Account', role=editor_role))

    def test_switch_is_off_by_default(self):
        self.assertFalse(baker.make('account.Role').requires_email_2fa)

    def test_editor_can_turn_the_switch_on(self):
        role = baker.make('account.Role', name='Pokladník')
        self.client.post(reverse('accounts:role:edit', args=[role.pk]),
                         {'name': 'Pokladník', 'requires_email_2fa': 'on'})
        role.refresh_from_db()
        self.assertTrue(role.requires_email_2fa)

    def test_edit_page_lists_active_accounts_of_the_role_without_email(self):
        role = baker.make('account.Role', requires_email_2fa=True)
        baker.make('account.Account', role=role, email=None, first_name='Bez', last_name='Mailu')
        baker.make('account.Account', role=role, email='', first_name='Prázdný', last_name='Mail')
        baker.make('account.Account', role=role, email='ma@example.com', first_name='Má', last_name='Mail')
        response = self.client.get(reverse('accounts:role:edit', args=[role.pk]))
        self.assertEqual({a.first_name for a in response.context['accounts_without_email']}, {'Bez', 'Prázdný'})
        self.assertContains(response, 'Bez Mailu')
