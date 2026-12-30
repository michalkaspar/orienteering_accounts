from datetime import date
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from freezegun import freeze_time
from model_bakery import baker

from orienteering_accounts.account.membership_check import MembershipCheckUnavailable, get_membership_check
from orienteering_accounts.account.models import Account
from orienteering_accounts.oris.tests.fixtures import club_member_payload, club_user_list_response


@freeze_time('2027-03-01 06:00:00')
@override_settings(MEMBERSHIP_CHECK_SEND_TO=['info@example.cz'], CLUB_ID='183')
class MembershipCheckTestCase(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.period = baker.make('account.PaymentPeriod', date_from=date(2027, 1, 1), date_to=date(2028, 2, 29))
        self.members = []
        self.registrations = {1: {}, 2: {}, 3: {}, 4: {}}
        for name in ('make_get_request', 'make_club_request'):
            patcher = mock.patch(f'orienteering_accounts.oris.client.ORISClient.{name}', side_effect=self._oris)
            patcher.start()
            self.addCleanup(patcher.stop)

        self._member(1, 'Adamová', sport=1)
        self._member(2, 'Bez', paid=False)
        self._member(3, 'Cyklista', sport=3, paid=False)
        self._member(4, 'Dráhová', sport=4)
        self._member(5, 'Emil', is_member_without_registration=True)
        self._member(6, 'Fuč', is_active=False)
        self._member(7, 'Gone', member_to='2027-02-28', paid=False)
        self._member(8, 'Host', account=False)

    def _member(self, user_id, last_name, sport=None, paid=True, account=True, member_to='2050-12-31', **kwargs):
        number = f'TZL000{user_id}'
        self.members.append(club_member_payload(
            user_id, user_id + 1000, number, 'a@example.cz', LastName=last_name, MemberFrom='2020-01-01', MemberTo=member_to
        ))
        if sport:
            self.registrations[sport][f'Reg_{user_id}'] = {
                'RegNo': number, 'UserID': str(user_id), 'Lic': 'C', 'FirstName': 'X', 'LastName': last_name, 'SI': '',
                'Paid': '1', 'ClubID': '183', 'Gender': 'M', 'Born': '80', 'Fee': '60',
            }
        if account:
            account = baker.make(Account, oris_id=user_id, registration_number=number, last_name=last_name, **kwargs)
            if paid:
                baker.make('account.Transaction', account=account, purpose='CLUB_MEMBERSHIP', period=self.period, amount=1)

    def _oris(self, endpoint, params=None, **kwargs):
        if endpoint == 'getClubUserList':
            return club_user_list_response(*self.members)
        return self.registrations[params['sport']]

    def test_lists(self):
        check = get_membership_check()

        def names(checked):
            return [c.member.last_name for c in checked]

        self.assertEqual(names(check.unregistered), ['Bez', 'Host'])
        self.assertEqual(names(check.unpaid), ['Bez', 'Cyklista', 'Host'])
        self.assertEqual(names(check.archived), ['Fuč'])

    def test_empty_answer_from_oris_is_not_a_finding(self):
        self.registrations = {1: {}, 2: {}, 3: {}, 4: {}}
        with self.assertRaises(MembershipCheckUnavailable):
            call_command('send_membership_check')
        self.assertEqual(mail.outbox, [])

    def test_email_waits_for_march(self):
        with freeze_time('2027-02-28 12:00:00'):
            call_command('send_membership_check')
        self.assertEqual(mail.outbox, [])

        call_command('send_membership_check')
        self.assertEqual(mail.outbox[0].to, ['info@example.cz'])
        self.assertIn('Cyklista', mail.outbox[0].alternatives[0][0])

    @override_settings(MEMBERSHIP_CHECK_SEND_TO=[])
    def test_missing_recipient_is_an_error(self):
        with self.assertRaises(CommandError):
            call_command('send_membership_check')

    def test_page(self):
        url = reverse('accounts:membership_check')
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(baker.make(Account, is_superuser=True))
        self.assertContains(self.client.get(url), 'Cyklista')

        cache.clear()
        self.members = []
        with self.assertLogs(level='ERROR'):
            self.assertContains(self.client.get(url), 'ORIS teď neposlal')
