from importlib import import_module

from django.apps import apps
from django.test import TestCase
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.account.choices import (
    LANDING_PAGE_ACCOUNTS, LANDING_PAGE_CLUB_EVENTS, LANDING_PAGE_EVENTS, LANDING_PAGE_MY_ACCOUNT,
)
from orienteering_accounts.account.models import Permission, Role

PASSWORD = 'Xk29!hdjq'


class LandingPageTestCase(TestCase):

    def _account(self, landing_page, *perm_codes, **kwargs):
        role = baker.make('account.Role', landing_page=landing_page)
        for code in perm_codes:
            role.permissions.add(Permission.objects.get_or_create(code=code, defaults={'name': code})[0])
        return baker.make('account.Account', role=role, **kwargs)

    def _assert_lands_on(self, account, url):
        self.client.force_login(account)
        self.assertRedirects(self.client.get('/'), url, fetch_redirect_response=False)

    def test_new_role_lands_on_my_account(self):
        self.assertEqual(Role().landing_page, LANDING_PAGE_MY_ACCOUNT)

    def test_anonymous_is_sent_to_login(self):
        self.assertRedirects(self.client.get('/'), '/login/?next=/', fetch_redirect_response=False)

    def test_member_lands_on_own_transactions(self):
        member = self._account(LANDING_PAGE_MY_ACCOUNT)
        self._assert_lands_on(member, reverse('accounts:transactions', args=[member.key]))

    def test_my_account_is_the_detail_for_account_with_view_account(self):
        account = self._account(LANDING_PAGE_MY_ACCOUNT, 'view_account')
        self._assert_lands_on(account, reverse('accounts:detail', args=[account.pk]))

    def test_accounts_landing_page(self):
        self._assert_lands_on(self._account(LANDING_PAGE_ACCOUNTS, 'view_account_list'), reverse('accounts:list'))

    def test_events_landing_page(self):
        self._assert_lands_on(self._account(LANDING_PAGE_EVENTS, 'view_event_list'), reverse('events:list'))

    def test_club_events_landing_page_needs_no_permission(self):
        self._assert_lands_on(self._account(LANDING_PAGE_CLUB_EVENTS), reverse('club_events:list'))

    def test_role_without_permission_for_its_landing_page_falls_back_to_my_account(self):
        for landing_page in (LANDING_PAGE_ACCOUNTS, LANDING_PAGE_EVENTS):
            account = self._account(landing_page)
            self._assert_lands_on(account, reverse('accounts:transactions', args=[account.key]))

    def test_account_without_role_lands_on_own_transactions(self):
        account = baker.make('account.Account', role=None)
        self._assert_lands_on(account, reverse('accounts:transactions', args=[account.key]))

    def test_superuser_without_role_lands_on_accounts(self):
        self._assert_lands_on(baker.make('account.Account', role=None, is_superuser=True), reverse('accounts:list'))

    def test_account_list_is_at_its_own_address(self):
        self.assertEqual(reverse('accounts:list'), '/accounts/')
        self.client.force_login(self._account(LANDING_PAGE_MY_ACCOUNT, 'view_account_list'))
        self.assertEqual(self.client.get('/accounts/').status_code, 200)

    def test_old_root_links_still_work(self):
        account = self._account(LANDING_PAGE_MY_ACCOUNT)
        self.assertEqual(self.client.get(f'/transactions/{account.key}/').status_code, 200)

    def test_login_uses_the_landing_page(self):
        account = self._account(LANDING_PAGE_EVENTS, 'view_event_list', 'view_account_list')
        account.set_password(PASSWORD)
        account.save()
        response = self.client.post(reverse('login'), {'username': account.registration_number, 'password': PASSWORD})
        self.assertRedirects(response, reverse('events:list'), fetch_redirect_response=False)

    def test_login_honours_next_parameter(self):
        account = self._account(LANDING_PAGE_EVENTS, 'view_event_list')
        account.set_password(PASSWORD)
        account.save()
        response = self.client.post(reverse('login') + '?next=/privacy-policy/',
                                    {'username': account.registration_number, 'password': PASSWORD})
        self.assertRedirects(response, '/privacy-policy/', fetch_redirect_response=False)

    def test_role_form_saves_landing_page(self):
        admin = self._account(LANDING_PAGE_ACCOUNTS, 'change_role')
        self.client.force_login(admin)
        role = baker.make('account.Role', name='Vedoucí')
        response = self.client.post(reverse('accounts:role:edit', args=[role.pk]),
                                    {'name': 'Vedoucí', 'landing_page': LANDING_PAGE_EVENTS})
        self.assertRedirects(response, reverse('accounts:role:list'), fetch_redirect_response=False)
        role.refresh_from_db()
        self.assertEqual(role.landing_page, LANDING_PAGE_EVENTS)


class LandingPageMigrationTestCase(TestCase):

    def test_existing_roles_keep_where_they_landed(self):
        migration = import_module('orienteering_accounts.account.migrations.0033_role_landing_page')
        view_list = Permission.objects.get_or_create(code='view_account_list', defaults={'name': 'x'})[0]
        view_one = Permission.objects.get_or_create(code='view_account', defaults={'name': 'y'})[0]
        other = Permission.objects.get_or_create(code='view_event', defaults={'name': 'z'})[0]
        admin, treasurer, leader, member = baker.make('account.Role', _quantity=4)
        admin.permissions.add(view_list, other)
        treasurer.permissions.add(view_one)
        leader.permissions.add(other)

        migration.keep_account_list_for_roles_that_see_it(apps, None)

        landing_pages = [Role.objects.get(pk=role.pk).landing_page for role in (admin, treasurer, leader, member)]
        self.assertEqual(landing_pages, [
            LANDING_PAGE_ACCOUNTS, LANDING_PAGE_ACCOUNTS, LANDING_PAGE_MY_ACCOUNT, LANDING_PAGE_MY_ACCOUNT,
        ])
