from datetime import date, timedelta
from io import StringIO
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from model_bakery import baker

from orienteering_accounts.account import models
from orienteering_accounts.account.models import Account, Role
from orienteering_accounts.oris.tests.fixtures import club_member_payload, club_user_list_response

TODAY = date.today()


@override_settings(CREATE_ACCOUNTS_FROM_ORIS_MEMBERSHIP=True, ACCOUNT_CREATED_EMAILS_SEND_TO=['info@example.cz'], CLUB_ID='183')
class AccountsFromMembershipTestCase(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        Role.objects.create(name='Člen')
        self.registered = {}
        self.members = [self._member(1, 'TZL1601', Birthday='2016-05-04', Gender='F', LastName='Nová')]
        for target in (
            mock.patch.object(models, 'google_client'),
            mock.patch('orienteering_accounts.oris.client.ORISClient.make_get_request', side_effect=self._oris),
            mock.patch('orienteering_accounts.oris.client.ORISClient.make_club_request', side_effect=self._oris),
        ):
            patched = target.start()
            self.addCleanup(target.stop)
            if target.attribute == 'google_client':
                self.google = patched

    def _member(self, user_id, number, days_from=-1, days_to=3650, **overrides):
        return club_member_payload(
            user_id, user_id + 1000, number, f'm{user_id}@example.cz',
            MemberFrom=(TODAY + timedelta(days=days_from)).isoformat(),
            MemberTo=(TODAY + timedelta(days=days_to)).isoformat(), **overrides,
        )

    def _oris(self, endpoint, params=None, **kwargs):
        if endpoint == 'getClubUserList':
            return club_user_list_response(*self.members)
        return self.registered if params['sport'] == 1 else {}

    def _import(self):
        cache.clear()
        call_command('import_accounts_from_oris')

    def test_member_without_registration_gets_an_account_once(self):
        self._import()
        self._import()

        account = Account.objects.get()
        self.assertEqual(
            (account.registration_number, account.oris_id, account.oris_club_member_id, account.gender, account.born_year),
            ('TZL1601', 1, 1001, 'F', 16),
        )
        self.assertEqual((account.email, account.role.name, account.licence), ('m1@example.cz', 'Člen', ''))
        self.google.add_member.assert_called_once()
        self.assertFalse(account.removed_from_google_workspace)
        self.assertEqual(len(mail.outbox), 1)

    def test_registration_later_completes_the_same_account(self):
        self._import()
        self.registered = {'Reg_1': {
            'RegNo': 'TZL1601', 'UserID': '1', 'Lic': 'C', 'FirstName': 'Chuck', 'LastName': 'Nová', 'SI': '1',
            'Paid': '1', 'ClubID': '183', 'Gender': 'F', 'Born': '16', 'Fee': '60',
        }}
        self._import()
        self.assertEqual(Account.objects.get().licence, 'C')
        self.assertEqual(len(mail.outbox), 1)

    def test_who_is_left_out(self):
        baker.make(Account, oris_id=5, registration_number='TZL7005', is_active=False)
        self.members = [
            self._member(2, 'TZL7002', days_from=-900, days_to=-1),  # former member
            self._member(3, 'TZL7003', days_from=1),  # not a member yet
            self._member(4, ''),  # no registration number yet
            self._member(5, 'TZL7005'),  # archived in the IS
        ]
        self._import()
        self.assertEqual(Account.all_objects.count(), 1)

    def test_membership_ending_today_is_still_valid(self):
        self.members = [self._member(2, 'TZL7002', days_to=0)]
        self._import()
        self.assertEqual(Account.objects.count(), 1)

    def test_switched_off_and_dry_run(self):
        with override_settings(CREATE_ACCOUNTS_FROM_ORIS_MEMBERSHIP=False):
            self._import()
        out = StringIO()
        call_command('import_accounts_from_oris', '--dry-run', stdout=out)
        self.assertIn('TZL1601 Nová', out.getvalue())
        self.assertFalse(Account.all_objects.exists())

    def test_google_outage_keeps_the_account(self):
        self.google.add_member.side_effect = OSError('Google is down')
        with self.assertLogs(level='ERROR'):
            self._import()
        self.assertTrue(Account.objects.get().removed_from_google_workspace)
        self.assertEqual(len(mail.outbox), 1)

    def test_one_broken_member_does_not_stop_the_others(self):
        self.members.append(self._member(2, 'TZL7002'))
        self.members[0]['Gender'] = 'too long value'
        with self.assertLogs(level='ERROR'):
            self._import()
        self.assertEqual(Account.objects.get().registration_number, 'TZL7002')

    def test_new_account_keeps_its_rights_until_the_payment_is_assigned(self):
        self._import()
        self.assertEqual(list(Account.get_accounts_to_remove_entry_rights_in_oris()), [])
        self.assertEqual(list(Account.get_accounts_to_remove_from_google_workspace()), [])

        Account.objects.update(created=timezone.now() - timedelta(days=31))
        self.assertEqual(len(list(Account.get_accounts_to_remove_entry_rights_in_oris())), 1)
        self.assertEqual(len(list(Account.get_accounts_to_remove_from_google_workspace())), 1)
