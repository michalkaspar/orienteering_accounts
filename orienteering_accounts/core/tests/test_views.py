from django.test import TestCase
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.core.changelog_data import CHANGELOG_ENTRIES
from orienteering_accounts.core.models import Settings


class ChangelogViewTestCase(TestCase):

    def test_changelog_page_renders_for_anonymous_user(self):
        response = self.client.get(reverse('changelog'))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'core/changelog.html')

    def test_changelog_entries_passed_in_context_sorted_newest_first(self):
        response = self.client.get(reverse('changelog'))

        dates = [entry['date'] for entry in response.context['changelog_entries']]

        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertEqual(len(response.context['changelog_entries']), len(CHANGELOG_ENTRIES))


class SettingsEditViewTestCase(TestCase):

    def setUp(self):
        self.url = reverse('settings_detail')

    def test_anonymous_user_is_redirected_to_login(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse('login')))

    def test_anonymous_user_cannot_change_settings(self):
        response = self.client.post(self.url, {'club_membership_deadline': '2030-01-01 00:00:00'})

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Settings.objects.filter(club_membership_deadline__year=2030).exists())

    def test_regular_member_gets_forbidden(self):
        self.client.force_login(baker.make('account.Account', is_superuser=False))

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 403)

    def test_superuser_can_view_and_change_settings(self):
        self.client.force_login(baker.make('account.Account', is_superuser=True))

        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)

        response = self.client.post(self.url, {'club_membership_deadline': '2030-01-01 00:00:00'})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Settings.objects.filter(club_membership_deadline__year=2030).exists())
