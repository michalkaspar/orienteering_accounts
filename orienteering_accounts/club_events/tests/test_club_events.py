import io
import zipfile
from datetime import date, datetime, timezone
from unittest import mock

import requests
from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from freezegun import freeze_time
from model_bakery import baker

from orienteering_accounts.account import choices
from orienteering_accounts.account.models import Permission
from orienteering_accounts.club_events.models import ClubEvent, RelayLeg, get_managed_accounts
from orienteering_accounts.club_events.questions import DRIVER, split_options
from orienteering_accounts.club_events.relays import check_team, is_relay_category

BUS = 'Pojedu s klubem'


def make_account(number, first_name, last_name, born_year=80, gender='M', *codes, **kwargs):
    role = baker.make('account.Role', name=f'Role {number}')
    role.permissions.set([
        Permission.objects.get_or_create(code=code, defaults={'name': code})[0] for code in codes
    ])
    return baker.make(
        'account.Account', registration_number=f'TZL{number}', first_name=first_name, last_name=last_name,
        born_year=born_year, gender=gender, role=role, oris_id=number,
        **{'email': f'{number}@example.cz', 'email2': '', **kwargs})


@freeze_time('2027-04-12 10:00:00')
class ClubEventsTestCase(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.parent = make_account(8001, 'Petr', 'Vzor', email='vzorovi@example.cz')
        cls.child = make_account(1051, 'Eliška', 'Vzorová', 10, 'F', email='Vzorovi@example.cz')
        cls.partner = make_account(8351, 'Jana', 'Vzorová', 83, 'F', email='vzorovi@example.cz')
        cls.leader = make_account(7401, 'Ivan', 'Kopecký', 74, 'M', choices.PERMISSION_CREATE_CLUB_EVENT)
        cls.other_leader = make_account(7402, 'Karel', 'Dlouhý', 77, 'M', choices.PERMISSION_CREATE_CLUB_EVENT)
        cls.committee = make_account(7403, 'Hana', 'Mapová', 89, 'F', choices.PERMISSION_MANAGE_ALL_CLUB_EVENTS)

    def make_event(self, questions=None, **kwargs):
        event = baker.make(ClubEvent, **{
            'kind': 'trip', 'own_name': 'Výjezd do Jizerek', 'date_from': date(2027, 5, 8), 'date_to': date(2027, 5, 9),
            'own_place': 'Bedřichov', 'deadline': datetime(2027, 5, 1, 18, tzinfo=timezone.utc), 'leader': self.leader,
            **kwargs,
        })
        for kind, options in (questions or {}).items():
            event.questions.create(kind=kind, options=options)
        return event

    def make_relay(self, categories=('H135', 'D105', 'D18'), **kwargs):
        race = baker.make(
            'event.Event', oris_id=9999, name='MČR štafet', date=date(2027, 10, 9), venue='Příbram',
            discipline={'oris_id': settings.ORIS_RELAY_RACE_IDS[0]}, organizer_1={'name': 'X'}, cancelled=False)
        return self.make_event({'category': list(categories)}, kind='relay', race=race, own_name='', date_from=None,
                               date_to=None, **kwargs)

    def url(self, name, event, *args):
        return reverse(f'club_events:{name}', args=[event.pk, *args])

    def sign_up(self, event, account, **data):
        return self.client.post(self.url('signup', event, account.pk), data)


class MemberTestCase(ClubEventsTestCase):

    def setUp(self):
        self.client.force_login(self.parent)

    def test_parent_manages_children_but_not_other_adults(self):
        self.assertEqual(get_managed_accounts(self.parent), [self.parent, self.child])

    def test_accounts_without_email_are_not_a_family(self):
        first = make_account(1101, 'A', 'A', 11, email=None)
        make_account(1102, 'B', 'B', 11, email=None)
        make_account(1103, 'C', 'C', 11, email='')
        self.assertEqual(get_managed_accounts(first), [first])

    def test_signs_up_a_child_changes_and_withdraws(self):
        event = self.make_event({'transport': [BUS, DRIVER], 'food': ['večeře', 'snídaně']})
        self.assertContains(self.client.get(self.url('detail', event), {'form': self.child.pk}), 'Uložit přihlášku')

        self.sign_up(event, self.child, transport=BUS, food=['večeře', 'snídaně'], note='bez laktózy')
        signup = event.signups.get()
        self.assertEqual((signup.account, signup.created_by), (self.child, self.parent))
        self.assertEqual(signup.answers, {'transport': BUS, 'food': ['večeře', 'snídaně']})

        self.sign_up(event, self.child, transport=DRIVER, seats=3)
        signup = event.signups.get()
        self.assertEqual((signup.answers, signup.seats, signup.note), ({'transport': DRIVER}, 3, ''))

        self.sign_up(event, self.child, transport=BUS, seats=3)
        self.assertIsNone(event.signups.get().seats)

        self.client.post(self.url('withdraw', event, self.child.pk))
        self.assertFalse(event.signups.exists())

    def test_single_choices_are_required(self):
        event = self.make_event({'category': ['T1', 'T2'], 'transport': [BUS, DRIVER], 'food': ['večeře']})
        self.assertContains(self.sign_up(event, self.parent), 'Ještě vyber: Kategorie nebo trať, Doprava')
        self.assertContains(self.sign_up(event, self.parent, category='T1', transport=DRIVER), 'Napiš, kolik lidí vezmeš.')
        self.sign_up(event, self.parent, category='made up', transport=BUS)
        self.assertFalse(event.signups.exists())

    def test_nothing_changes_after_the_deadline(self):
        event = self.make_event(deadline=datetime(2027, 4, 11, tzinfo=timezone.utc))
        self.sign_up(event, self.parent)
        self.assertFalse(event.signups.exists())
        event.signups.create(account=self.parent)
        self.client.post(self.url('withdraw', event, self.parent.pk))
        self.assertTrue(event.signups.exists())
        page = self.client.get(self.url('detail', event), {'form': self.parent.pk})
        self.assertNotContains(page, 'Uložit přihlášku')

    def test_cannot_sign_up_other_people(self):
        event = self.make_event()
        for account in (self.partner, self.leader):
            self.assertEqual(self.sign_up(event, account).status_code, 403)
            self.assertEqual(self.client.post(self.url('withdraw', event, account.pk)).status_code, 403)

    def test_sees_only_names_of_the_others(self):
        event = self.make_event({'food': ['večeře se spolubydlícím']})
        event.signups.create(account=self.leader, note='tajná poznámka', answers={'food': ['večeře se spolubydlícím']})
        page = self.client.get(self.url('detail', event))
        self.assertContains(page, 'Ivan Kopecký')
        self.assertNotContains(page, 'tajná poznámka')
        self.assertNotContains(page, 'večeře se spolubydlícím')

    def test_leader_pages_are_forbidden(self):
        event = self.make_event()
        signup = event.signups.create(account=self.parent)
        urls = [self.url(name, event) for name in (
            'manage', 'edit', 'contacts', 'contacts_file', 'lodging_file', 'add_member', 'add_guest')]
        urls.append(self.url('edit_signup', event, signup.pk))
        for account in (self.parent, self.other_leader):
            self.client.force_login(account)
            for url in urls:
                with self.subTest(url=url, account=account):
                    self.assertEqual(self.client.get(url).status_code, 403)
            for url in (self.url('teams', event), self.url('delete', event), self.url('delete_signup', event, signup.pk)):
                self.assertEqual(self.client.post(url).status_code, 403)

    def test_anonymous_user_is_sent_to_login(self):
        event = self.make_event()
        self.client.logout()
        for url in (reverse('club_events:list'), reverse('club_events:create'),
                    *(self.url(name, event) for name in ('detail', 'manage', 'contacts', 'contacts_file'))):
            self.assertTrue(self.client.get(url)['Location'].startswith('/login/'), url)

    def test_list(self):
        event = self.make_event()
        event.signups.create(account=self.child)
        self.make_event(own_name='Stará akce', date_from=date(2027, 3, 1), date_to=None)
        self.make_event(own_name='Dávná akce', date_from=date(2026, 3, 1), date_to=None)
        page = self.client.get(reverse('club_events:list'))
        self.assertContains(page, 'Přihlášeno: Eliška')
        self.assertEqual([e.name for e in page.context['past']], ['Stará akce'])
        self.assertNotContains(page, 'Vypsat akci')
        self.assertNotContains(page, 'Správa přihlášek')

    def test_menu_leads_only_to_allowed_pages(self):
        page = self.client.get(reverse('club_events:list'))
        self.assertNotContains(page, f'href="{reverse("events:list")}"')
        account_url = reverse('accounts:transactions', args=[self.parent.key])
        self.assertContains(page, account_url)
        # The account is the first page after the login, it leads to the events
        self.assertContains(self.client.get(account_url), reverse('club_events:list'))
        self.client.logout()
        self.assertNotContains(self.client.get(account_url), reverse('club_events:list'))


class LeaderTestCase(ClubEventsTestCase):

    def setUp(self):
        self.client.force_login(self.leader)

    def get_form_data(self, **kwargs):
        return {
            'kind': 'training', 'own_name': 'Mapová středa', 'date_from': '2027-04-21', 'time_from': '16:00',
            'own_place': 'Jižní Svahy', 'deadline': '2027-04-20T16:00', 'leader': self.leader.pk,
            'ask_category': 'on', 'options_category': 'T1 (9 km), T2, T3 (4,5 km)', **kwargs,
        }

    def test_creates_an_event(self):
        self.assertContains(self.client.get(reverse('club_events:create')), 'Člen uvidí')
        response = self.client.post(reverse('club_events:create'), self.get_form_data())
        event = ClubEvent.objects.get()
        self.assertRedirects(response, self.url('manage', event))
        self.assertEqual(event.questions.get().options, ['T1 (9 km)', 'T2', 'T3 (4,5 km)'])
        self.assertEqual(event.deadline, datetime(2027, 4, 20, 14, tzinfo=timezone.utc))
        self.assertEqual(event.legs, 3)

    def test_member_cannot_create_an_event(self):
        self.client.force_login(self.parent)
        self.assertEqual(self.client.post(reverse('club_events:create'), self.get_form_data()).status_code, 403)

    def test_invalid_event(self):
        for data, message in (
            ({'own_name': ''}, 'Toto pole je třeba vyplnit.'),
            ({'date_to': '2027-04-20'}, 'Konec je dřív než začátek.'),
            ({'deadline': '2027-04-22T10:00'}, 'Přihlášky končí až po akci.'),
            ({'options_category': ' , '}, 'Napiš aspoň jednu možnost.'),
            ({'kind': 'relay'}, 'Vyber závod.'),
        ):
            with self.subTest(message=message):
                response = self.client.post(reverse('club_events:create'), self.get_form_data(**data))
                self.assertContains(response, message)
        self.assertFalse(ClubEvent.objects.exists())

    def test_relay_takes_the_date_from_oris(self):
        event = self.make_relay()
        race = event.race
        event.delete()
        self.client.post(reverse('club_events:create'), self.get_form_data(kind='relay', race=race.pk, legs=2))
        event = ClubEvent.objects.get()
        self.assertEqual((event.name, event.place, event.starts_on, event.date_from), ('MČR štafet', 'Příbram', race.date, None))
        self.assertEqual(event.legs, 2)
        self.assertContains(self.client.get(reverse('club_events:list')), 'MČR štafet')

    def test_chosen_option_cannot_be_removed(self):
        event = self.make_event({'category': ['T1', 'T2']})
        event.signups.create(account=self.parent, answers={'category': 'T2'})
        self.assertContains(self.client.get(self.url('edit', event)), 'T1, T2')
        response = self.client.post(self.url('edit', event), self.get_form_data(options_category='T1, T3'))
        self.assertContains(response, 'nech to v seznamu: T2')
        self.client.post(self.url('edit', event), self.get_form_data(options_category='T2, T3'))
        self.assertEqual(event.questions.get().options, ['T2', 'T3'])

    def test_event_with_entries_cannot_be_deleted(self):
        event = self.make_event()
        signup = event.signups.create(account=self.parent)
        self.client.post(self.url('delete', event))
        self.assertTrue(ClubEvent.objects.exists())
        self.client.post(self.url('delete_signup', event, signup.pk))
        self.client.post(self.url('delete', event))
        self.assertFalse(ClubEvent.objects.exists())

    def test_totals(self):
        event = self.make_event({'transport': [BUS, DRIVER], 'lodging': ['pátek', 'sobota']})
        event.signups.create(account=self.parent, answers={'transport': DRIVER, 'lodging': ['sobota']}, seats=3)
        event.signups.create(account=self.child, answers={'transport': BUS, 'lodging': ['pátek', 'sobota']})
        event.signups.create(account=self.partner)
        transport, lodging = self.client.get(self.url('manage', event)).context['totals']
        self.assertEqual((transport['options'], transport['seats'], transport['unanswered']), ([(BUS, 1), (DRIVER, 1)], 3, 1))
        self.assertEqual((lodging['options'], lodging['unanswered']), ([('pátek', 1), ('sobota', 2)], 0))

    def test_signs_up_a_member_after_the_deadline_without_answers(self):
        event = self.make_event({'category': ['T1']}, deadline=datetime(2027, 4, 1, tzinfo=timezone.utc))
        url = f'{self.url("add_member", event)}?account={self.parent.pk}'
        self.assertContains(self.client.get(url), 'Petr Vzor')
        self.client.post(url, {'note': 'volal'})
        self.client.post(url, {'category': 'T1'})
        signup = event.signups.get()
        self.assertEqual((signup.account, signup.created_by, signup.answers), (self.parent, self.leader, {'category': 'T1'}))
        self.assertEqual(self.client.get(self.url('add_member', event)).status_code, 404)

    def test_adds_a_guest(self):
        event = self.make_event({'transport': [BUS]})
        data = {'guest_name': 'Radek Host', 'guest_club': 'SKM', 'guest_birthday': '1979-06-07', 'guest_gender': 'M',
                'guest_phone': '+420 000 000 099', 'guest_address': 'Ukázková 5', 'transport': BUS}
        self.assertContains(self.client.post(self.url('add_guest', event), {**data, 'guest_birthday': '2030-01-01'}),
                            'Zkontroluj datum narození.')
        self.client.post(self.url('add_guest', event), data)
        guest = event.signups.get()
        self.assertEqual((guest.name, guest.age, guest.gender, guest.answers), ('Radek Host', 48, 'M', {'transport': BUS}))
        self.client.post(self.url('edit_signup', event, guest.pk), {**data, 'guest_club': 'KHK'})
        self.assertContains(self.client.get(self.url('manage', event)), '(host, KHK)')

    def test_committee_manages_events_of_others(self):
        event = self.make_event()
        self.client.force_login(self.committee)
        self.assertEqual(self.client.get(self.url('manage', event)).status_code, 200)


class RelayTestCase(ClubEventsTestCase):

    def setUp(self):
        self.client.force_login(self.leader)
        self.event = self.make_relay()
        self.runners = [self.event.signups.create(account=account) for account in (self.parent, self.leader, self.other_leader)]

    def save(self, action='', **legs):
        return self.client.post(self.url('teams', self.event), {'action': action, **legs})

    def make_team(self, category='H135', runners=()):
        team = self.event.teams.create(category=category)
        for number, signup in enumerate(runners, start=1):
            team.legs.create(number=number, signup=signup)
        return team

    def test_builds_and_publishes_a_team(self):
        self.save('add')
        team = self.event.teams.get()
        fields = {f'leg_{team.pk}_{number}': signup.pk for number, signup in enumerate(self.runners, start=1)}
        self.save(**{f'category_{team.pk}': 'H135'}, **fields)
        page = self.client.get(self.url('manage', self.event))
        self.assertContains(page, 'Dohromady 150 let, stačí na H135')

        self.client.force_login(self.parent)
        self.assertNotContains(self.client.get(self.url('detail', self.event)), 'úsek')
        self.client.force_login(self.leader)
        self.save('publish', **{f'category_{team.pk}': 'H135'}, **fields)
        self.client.force_login(self.parent)
        self.assertContains(self.client.get(self.url('detail', self.event)),
                            'Běží H135, 1. úsek. Ve štafetě: Ivan Kopecký, Karel Dlouhý')

        # Any change hides the teams until they are published again
        self.client.force_login(self.leader)
        self.save(**{f'category_{team.pk}': 'D105'}, **fields)
        self.event.refresh_from_db()
        self.assertFalse(self.event.teams_published)

    def test_saving_without_a_change_keeps_the_teams_published(self):
        team = self.make_team(runners=self.runners)
        ClubEvent.objects.update(teams_published=True)
        self.save(**{f'category_{team.pk}': 'H135'},
                  **{f'leg_{team.pk}_{number}': signup.pk for number, signup in enumerate(self.runners, start=1)})
        self.event.refresh_from_db()
        self.assertTrue(self.event.teams_published)

    def test_nobody_is_in_two_teams(self):
        first, second = self.make_team(), self.make_team()
        runner = self.runners[0].pk
        response = self.client.post(self.url('teams', self.event), {
            f'category_{first.pk}': 'H135', f'leg_{first.pk}_1': runner, f'leg_{first.pk}_2': runner,
            f'category_{second.pk}': 'H135', f'leg_{second.pk}_1': runner,
        }, follow=True)
        self.assertContains(response, 'Petr Vzor už v jiné štafetě je.')
        self.assertEqual(RelayLeg.objects.count(), 1)

    def test_swaps_runners(self):
        team = self.make_team(runners=self.runners[:2])
        self.save(**{f'category_{team.pk}': 'H135', f'leg_{team.pk}_1': self.runners[1].pk, f'leg_{team.pk}_2': self.runners[0].pk})
        self.assertEqual(list(team.legs.order_by('number').values_list('signup', flat=True)),
                         [self.runners[1].pk, self.runners[0].pk])

    def test_team_missing_in_the_form_is_kept(self):
        self.make_team(runners=self.runners[:1])
        self.save('add')
        self.assertEqual(RelayLeg.objects.count(), 1)
        self.assertEqual(self.event.teams.count(), 2)

    def test_signup_of_another_event_is_ignored(self):
        team = self.make_team()
        stranger = self.make_event().signups.create(account=self.parent)
        self.save(**{f'category_{team.pk}': 'H135', f'leg_{team.pk}_1': stranger.pk})
        self.assertFalse(RelayLeg.objects.exists())

    def test_removed_team_and_withdrawn_runner_are_free(self):
        team = self.make_team(runners=self.runners)
        self.runners[0].delete()
        self.assertEqual(team.legs.count(), 2)
        self.save(f'remove:{team.pk}')
        page = self.client.get(self.url('manage', self.event))
        self.assertEqual(len(page.context['unassigned']), 2)

    def test_checks(self):
        def runner(age, gender='M'):
            return mock.Mock(age=age, gender=gender)

        for category, runners, state, message in (
            ('D21', [runner(20), runner(20, 'F')], 'wrong', 'muž'),
            ('H18', [runner(19)], 'wrong', 'nad věkovým limitem'),
            ('H18', [runner(18), runner(17)], 'waiting', 'Chybí 1 člověk'),
            ('H21', [], 'waiting', 'Chybí 3 lidi'),
            ('H135', [runner(40)], 'waiting', 'zatím dohromady 40 let'),
            ('H135', [runner(40)] * 3, 'wrong', 'na H135 chybí 15'),
            ('H135', [runner(45)] * 3, 'ok', 'Dohromady 135 let'),
            ('MIX', [runner(45)] * 3, 'ok', 'kompletní'),
        ):
            with self.subTest(category=category, message=message):
                result = check_team(category, runners, 3)
                self.assertEqual(result.state, state)
                self.assertIn(message, result.message)

        self.assertTrue(is_relay_category('D105'))
        self.assertFalse(is_relay_category('Podle potřeby'))


class ContactsTestCase(ClubEventsTestCase):

    def setUp(self):
        self.client.force_login(self.leader)
        self.event = self.make_event({'lodging': ['sobota–neděle']})
        self.event.signups.create(account=self.parent, answers={'lodging': ['sobota–neděle']})
        self.event.signups.create(account=self.child)
        self.event.signups.create(
            guest_name='Radek Host', guest_club='SKM', guest_gender='M', guest_birthday=date(1979, 6, 7),
            guest_phone='+420 000 000 099', guest_address='=1+1', answers={'lodging': ['sobota–neděle']})
        members = {
            self.parent.oris_id: self._member(phone='+420 000 000 001'), self.child.oris_id: self._member(phone=' ')}
        patcher = mock.patch(
            'orienteering_accounts.club_events.contacts.ORISClient.get_club_members', return_value=members)
        self.oris = patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def _member(**kwargs):
        return mock.Mock(**{
            'street': 'Vzorová 1', 'city': 'Zlín', 'zip_code': '760 01', 'birthday': date(1980, 2, 3),
            'personal_number': '800203/0000', **kwargs})

    def test_page(self):
        page = self.client.get(self.url('contacts', self.event))
        for text in ('+420 000 000 001', '03.02.1980', 'Vzorová 1, 760 01 Zlín', 'Bez telefonu v ORISu: Eliška Vzorová'):
            self.assertContains(page, text)
        self.assertNotContains(page, '800203')
        self.assertEqual(page['Cache-Control'], 'no-store')

    def test_contacts_for_a_phone(self):
        content = self.client.get(self.url('contacts_file', self.event)).content.decode()
        self.assertEqual(content.count('BEGIN:VCARD'), 2)
        self.assertIn('N:Vzor;Petr;;;\r\nFN:Petr Vzor\r\nORG:SKOB Zlín\r\nTEL;TYPE=CELL:+420 000 000 001\r\n', content)
        self.assertIn('N:Host;Radek;;;\r\nFN:Radek Host\r\nORG:SKM\r\n', content)

    def test_lodging_sheet_has_only_who_wants_it_and_no_formulas(self):
        content = self.client.get(self.url('lodging_file', self.event)).content
        with zipfile.ZipFile(io.BytesIO(content)) as sheet:
            texts = sheet.read('xl/sharedStrings.xml').decode()
            cells = sheet.read('xl/worksheets/sheet1.xml').decode()
        self.assertIn('Petr Vzor', texts)
        self.assertNotIn('Eliška', texts)
        self.assertIn('=1+1', texts)
        self.assertNotIn('<f>', cells)

    def test_oris_out_of_order(self):
        self.oris.side_effect = requests.ConnectionError()
        page = self.client.get(self.url('contacts', self.event))
        self.assertContains(page, 'ORIS teď neodpovídá.')
        self.assertContains(page, '+420 000 000 099')
        self.assertRedirects(self.client.get(self.url('contacts_file', self.event)), self.url('contacts', self.event))


class OptionsTestCase(TestCase):

    def test_split_options(self):
        self.assertEqual(split_options('T1 (9 km), T2,T3 (4,5 km),\n T2 ,'), ['T1 (9 km)', 'T2', 'T3 (4,5 km)'])
