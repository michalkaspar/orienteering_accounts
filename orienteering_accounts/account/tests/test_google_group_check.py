from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from model_bakery import baker

from orienteering_accounts.account.google_group_check import GoogleGroupCheckUnavailable
from orienteering_accounts.account.models import Account
from orienteering_accounts.google.client import GoogleAPIClient, client

ADMIN = override_settings(ACCOUNT_CREATED_EMAILS_SEND_TO=['spravce@example.cz'])


@ADMIN
class GoogleGroupCheckTestCase(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self._account('0001', 'a@x.cz', 'a2@x.cz')
        self._account('0002', 'Family@x.cz')
        self._account('0003', 'family@x.cz', is_active=False)
        self._account('0004', 'old@x.cz', is_active=False)
        self._account('0005', 'late@x.cz', removed_from_google_workspace=True)
        self._account('0006', None)

    def _account(self, number, email, email2='', is_active=True, **kwargs):
        baker.make(Account, registration_number=f'TZL{number}', email=email, email2=email2, is_active=is_active, **kwargs)

    def _run(self, *emails, **options):
        mail.outbox.clear()
        members = [{'email': email} for email in emails] + [{'type': 'CUSTOMER'}]
        with mock.patch.object(client, 'get_group_members', return_value=members if emails else []):
            call_command('check_google_group', **options)
        return mail.outbox[0].body if mail.outbox else None

    def test_everything_matches(self):
        self.assertIsNone(self._run('A@x.cz', 'a2@x.cz', 'family@x.cz'))

    def test_differences(self):
        body = self._run('a@x.cz', 'family@x.cz', 'old@x.cz', 'trener@x.cz')
        missing, extra = body.split('Ve skupině jsou navíc')
        self.assertIn('a2@x.cz', missing)
        self.assertNotIn('late@x.cz', body)
        self.assertNotIn('family@x.cz', body)
        self.assertIn('old@x.cz', extra)
        self.assertIn('archivovaný účet', extra)
        self.assertIn('trener@x.cz, v ISu tuhle adresu nikdo nemá', extra)

    def test_the_same_differences_are_sent_once(self):
        self.assertIsNotNone(self._run('a@x.cz', 'family@x.cz'))
        self.assertIsNone(self._run('a@x.cz', 'family@x.cz'))
        self.assertIsNotNone(self._run('a@x.cz', 'family@x.cz', force=True))
        self.assertIsNotNone(self._run('a@x.cz'))
        self.assertIsNone(self._run('a@x.cz', 'a2@x.cz', 'family@x.cz'))
        self.assertIsNotNone(self._run('a@x.cz'))

    def test_empty_answer_of_google_is_an_error(self):
        with self.assertRaises(GoogleGroupCheckUnavailable):
            self._run()

    def test_all_pages_of_the_group_are_read(self):
        members = mock.Mock()
        pages = [mock.Mock(), mock.Mock()]
        pages[0].execute.return_value = {'members': [{'email': 'first@x.cz'}]}
        pages[1].execute.return_value = {'members': [{'email': 'Second@x.cz'}]}
        members.list.return_value = pages[0]
        members.list_next.side_effect = [pages[1], None]
        with mock.patch.object(GoogleAPIClient, 'members_service', new_callable=mock.PropertyMock) as service:
            service.return_value.members.return_value = members
            self.assertTrue(client.has_member('second@x.cz'))
