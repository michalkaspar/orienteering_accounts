from unittest import mock

import requests
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.account import models
from orienteering_accounts.account.models import Account, Permission
from orienteering_accounts.core.models import ChangeLog
from orienteering_accounts.oris.client import ORISClient
from orienteering_accounts.oris.models import ClubMember
from orienteering_accounts.oris.tests import fixtures


class FakeORIS:
    """Keeps one member and changes them the way editPerson is documented."""

    def __init__(self, **details):
        self.member = fixtures.club_member_payload(7, 70, 'TZL8001', 'petr@example.com', **details)
        self.edits, self.ignored, self.fail_edit, self.edit_status = [], (), False, 'OK'

    def post(self, url, data, **kwargs):
        method, result, status = data['method'], {}, 'OK'
        if method == 'getClubUserList':
            result = fixtures.club_user_list_response(dict(self.member))
        elif method == 'editPerson':
            self.edits.append(data)
            if self.fail_edit:
                raise requests.ReadTimeout('secret-key')
            status = self.edit_status
            for name, param in {**ORISClient.PERSON_REQUIRED, **ORISClient.PERSON_OPTIONAL}.items():
                if param in data and name not in self.ignored:
                    self.member[ClubMember.__fields__[name].alias] = data[param]
            self.member['Zip'] = self.member['Zip'].replace(' ', '')
        return mock.Mock(status_code=200, is_redirect=False, json=lambda: {'Status': status, 'Data': result})


class PersonalDataTestCase(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.google = mock.patch.object(models, 'google_client').start()
        self.oris = FakeORIS(SI2='123', SISport2=2, IOFID=5)
        mock.patch('orienteering_accounts.oris.client.requests.post', self.oris.post).start()
        self.addCleanup(mock.patch.stopall)
        self.member = baker.make(
            Account, registration_number='TZL8001', oris_id=7, first_name='Chuck', last_name='Norris', si='7207026',
            email='petr@example.com', email2='', is_active=True)
        role = baker.make('account.Role')
        for code in ('edit_account', 'view_account'):
            role.permissions.add(Permission.objects.get_or_create(code=code, defaults={'name': code})[0])
        self.admin = baker.make(Account, registration_number='TZL8002', oris_id=8, email='admin@example.com', role=role)
        self.url = reverse('accounts:personal_data', args=[self.member.pk])
        self.client.force_login(self.member)

    def _save(self, **changes):
        form = self.client.get(self.url).context['form']
        data = {name: form[name].value() for name in form.fields}
        return self.client.post(self.url, {**data, **changes}, follow=True)

    def test_only_the_member_and_the_administrators_get_there(self):
        page = self.client.get(self.url)
        self.assertContains(page, '+420000000000')
        self.assertNotContains(page, '700101')
        self.assertEqual(page['Cache-Control'], 'no-store')
        self.client.force_login(baker.make(Account, registration_number='TZL8003', email='petr@example.com'))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, {'phone': '777123456'}).status_code, 403)
        self.client.logout()
        self.assertRedirects(self.client.get(self.url), f'/login/?next={self.url}', fetch_redirect_response=False)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.oris.edits, [])

    def test_link_is_shown_only_to_the_member(self):
        account_page = reverse('accounts:transactions', args=[self.member.key])
        self.assertContains(self.client.get(account_page), self.url)
        self.client.logout()
        self.assertNotContains(self.client.get(account_page), self.url)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse('accounts:detail', args=[self.member.pk])), self.url)

    def test_change_goes_to_oris_with_everything_else_unchanged(self):
        self.assertContains(self._save(phone='+420 777 123 456', si='8000001'), 'Údaje jsou uložené v ORISu.')
        edit, = self.oris.edits
        self.assertEqual(
            {key: edit[key] for key in ('userid', 'firstname', 'email', 'street', 'gpslat', 'si2', 'sisport2', 'iofid')},
            {'userid': 7, 'firstname': 'Chuck', 'email': 'petr@example.com', 'street': 'Ulice 1', 'gpslat': 50.0,
             'si2': '123', 'sisport2': 2, 'iofid': 5})
        self.assertEqual((edit['phone'], edit['si']), ('+420 777 123 456', '8000001'))
        self.assertNotIn('si3', edit)
        self.assertNotIn('persnum', edit)
        self.member.refresh_from_db()
        self.assertEqual((self.member.si, self.member.email), ('8000001', 'petr@example.com'))
        self.assertEqual(ChangeLog.objects.get().instance, self.member)

    def test_new_address_drops_the_old_point_on_the_map(self):
        self._save(street='Nová 2')
        self.assertEqual((self.oris.edits[0]['gpslat'], self.oris.edits[0]['gpslon']), (0, 0))

    def test_second_card_can_be_removed(self):
        self._save(si2='')
        self.assertEqual(self.oris.member['SI2'], '')

    def test_nothing_changed(self):
        self.assertContains(self._save(), 'Nic se nezměnilo.')
        self.assertEqual(self.oris.edits, [])

    def test_wrong_values(self):
        page = self._save(phone='nemám', si='12a', street='')
        for name in ('phone', 'si', 'street'):
            self.assertTrue(page.context['form'].errors[name])
        self.assertEqual(self.oris.edits, [])

    def test_odd_old_values_do_not_block_other_changes(self):
        self.oris.member.update(Phone='doma', Country='US', SIType=9)
        self._save(city='Zlín')
        self.assertEqual((self.oris.member['City'], self.oris.member['Phone'], self.oris.member['Country']), ('Zlín', 'doma', 'US'))

    def test_member_cannot_change_the_name_and_the_email(self):
        self.assertContains(self._save(email='x@example.com', last_name='Jiný'), 'Nic se nezměnilo.')
        self.assertEqual(self.oris.edits, [])

    def test_administrator_changes_the_email(self):
        self.client.force_login(self.admin)
        self._save(email='nova@example.com', last_name='Nový')
        self.member.refresh_from_db()
        self.assertEqual((self.member.email, self.member.last_name), ('nova@example.com', 'Nový'))
        self.assertEqual(self.google.delete_member.call_args[0], ('petr@example.com',))
        self.assertEqual(self.google.add_member.call_args[0], ('nova@example.com',))

    def test_google_failure_keeps_the_change(self):
        self.google.add_member.side_effect = OSError()
        self.client.force_login(self.admin)
        self.assertContains(self._save(email='nova@example.com'), 'Údaje jsou uložené v ORISu.')
        self.member.refresh_from_db()
        self.assertEqual(self.member.email, 'nova@example.com')

    def test_change_that_oris_did_not_take_is_reported(self):
        self.oris.ignored, self.oris.edit_status = ('phone',), 'Some values were refused'
        page = self._save(phone='777123456', city='Zlín')
        self.assertContains(page, 'ORIS neuložil: Telefon.')
        self.assertContains(page, 'value="Zlín"')

    def test_oris_formats_the_values_its_own_way(self):
        self.assertContains(self._save(zip_code='760 02'), 'Údaje jsou uložené v ORISu.')

    def test_failure_keeps_the_form_and_the_key_out_of_the_log(self):
        self.oris.fail_edit = True
        with self.assertLogs('orienteering_accounts', 'ERROR') as logs:
            page = self._save(phone='777123456')
        self.assertContains(page, 'ORIS změnu nepotvrdil.')
        self.assertContains(page, 'value="777123456"')
        self.assertNotIn('secret-key', ''.join(logs.output))

    def test_oris_out_of_order(self):
        with mock.patch('orienteering_accounts.oris.client.requests.post', side_effect=requests.ConnectionError()):
            self.assertContains(self.client.get(self.url), 'ORIS teď neodpovídá.')
            self.assertContains(self.client.post(self.url, {'phone': '777123456'}), 'Změny se neuložily')

    def test_member_missing_in_oris(self):
        self.oris.member['UserID'] = '99'
        self.assertContains(self.client.get(self.url), 'mezi členy klubu nevidíme')
