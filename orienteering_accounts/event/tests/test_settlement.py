import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import requests
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.account.models import Account, Transaction, YearEndRanking
from orienteering_accounts.account.management.commands.import_ranking_from_oris import Command as RankingCommand
from orienteering_accounts.entry.models import Entry, EntryCost
from orienteering_accounts.event.models import Event, SharedCost
from orienteering_accounts.event.settlement import Settlement, split_equally
from orienteering_accounts.oris import choices as oris_choices
from orienteering_accounts.oris.models import Gender

CLIENT = 'orienteering_accounts.oris.client.ORISClient.'
SIGNALS = 'orienteering_accounts.account.signals.'

CHAMPIONSHIP, A, B, WINTER, MULTI_STAGE, REGIONAL = 1, 2, 3, 13, 16, 4


class SettlementTestCase(TestCase):

    def setUp(self):
        cache.clear()
        for name, value in (
            ('get_event_results', {}), ('get_club_event_balance', None), ('get_registered_users', []),
        ):
            patcher = mock.patch(CLIENT + name, return_value=value)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        self.leader = baker.make(Account, leader_key=uuid.uuid4(), registration_number='TZL7001', first_name='Jana', last_name='Vedoucí')
        self.event = self.make_event()

    def make_event(self, level=REGIONAL, discipline=2, sport=1, day=date(2027, 5, 8), **kwargs):
        return baker.make(
            Event, date=day, level={'oris_id': level}, discipline={'oris_id': discipline}, sport={'oris_id': sport},
            organizer_1={'abbr': 'XXX', 'name': 'X'}, leader=self.leader, additional_services={}, exchange_rate=Decimal(1),
            categories_data={str(i): {'Name': name, 'Fee': '100'} for i, name in enumerate(('H12', 'D16', 'H21', 'H40', 'HDR'))},
            **kwargs
        )

    def make_entry(self, category='H40', born_year=75, event=None, account=None, fee=100, licence='C', services=(), **kwargs):
        if account is None:
            number = f'TZL{born_year:02}{Account.all_objects.count():02}'
            account = baker.make(
                Account, born_year=born_year, registration_number=number, licence=licence, last_name=number,
                email2='', init_balance=0, **kwargs
            )
        return baker.make(
            Entry, event=event or self.event, account=account, category_name=category, fee=fee, additional_services=list(services)
        )

    def cost(self, kind, total, **kwargs):
        return SharedCost(event=self.event, kind=kind, total=total, **kwargs)

    def settle(self, *costs, overrides=None):
        ids = {entry.pk for entry in self.event.entries.all()}
        return Settlement(self.event, [(f'costs-{i}', cost, ids) for i, cost in enumerate(costs)], overrides)

    def club_and_member(self, settlement, entry, key):
        person = next(person for person in settlement.people if person.entry == entry)
        item = next(item for item in person.items if item.key == key)
        return int(item.club), int(item.member)


class RulesTestCase(SettlementTestCase):

    def test_transport(self):
        cases = {
            'adult': (dict(born_year=75), 100), 'youth': (dict(born_year=12), 100),
            'small child': (dict(born_year=21), 100), 'inactive': (dict(born_year=74, is_inactive_member=True), 0),
        }
        entries = {name: self.make_entry(**kwargs) for name, (kwargs, _club) in cases.items()}
        for level, is_paid in ((REGIONAL, True), (CHAMPIONSHIP, True), (WINTER, False), (18, False), (MULTI_STAGE, False), (21, False)):
            self.event.level = {'oris_id': level}
            settlement = self.settle(self.cost('TRANSPORT', 400))
            for name, (_kwargs, club) in cases.items():
                with self.subTest(level=level, member=name):
                    expected = club if is_paid else 0
                    self.assertEqual(self.club_and_member(settlement, entries[name], 'costs-0'), (expected, 100 - expected))

    def test_small_child_pays_the_entry_fee(self):
        entry = self.make_entry('HDR', born_year=21)
        self.assertEqual(self.club_and_member(self.settle(), entry, 'fee'), (0, 100))

    def test_food_is_always_paid_by_the_member(self):
        entry = self.make_entry()
        cost = self.cost('FOOD', 200, contribution='ALL')
        settlement = self.settle(cost, overrides={(entry.pk, 'costs-0'): Decimal(50)})
        self.assertEqual(self.club_and_member(settlement, entry, 'costs-0'), (0, 200))

    def test_accommodation_at_championships(self):
        entries = {
            'H21': self.make_entry('H21', 0), 'D16': self.make_entry('D16', 11), 'H40': self.make_entry('H40', 80),
            'H12': self.make_entry('H12', 15),
        }
        self.event.level = {'oris_id': CHAMPIONSHIP}
        for discipline, nights, total, expected in ((2, 1, 2000, 400), (5, 2, 4000, 800), (2, 2, 1200, 300), (9, 1, 2000, 0)):
            self.event.discipline = {'oris_id': discipline}
            settlement = self.settle(self.cost('ACCOMMODATION', total, nights=nights))
            for category, entry in entries.items():
                with self.subTest(discipline=discipline, nights=nights, category=category):
                    club = expected if category in ('H21', 'D16') else 0
                    self.assertEqual(self.club_and_member(settlement, entry, 'costs-0'), (club, total // 4 - club))

        self.event.discipline = {'oris_id': 2}
        settlement = self.settle(self.cost('ACCOMMODATION', 2000, is_in_beds=False))
        self.assertEqual(settlement.club, self.settle().club)

    def test_accommodation_at_a_ranking_depends_on_licence_and_ranking(self):
        def member(licence, position=None):
            entry = self.make_entry(licence=licence)
            if position:
                YearEndRanking.objects.create(account=entry.account, year=2026, position=position)
                YearEndRanking.objects.create(account=entry.account, year=2025, position=1)
            return entry

        entries = [
            (member('E'), 300), (member('A'), 300), (member('R'), 300), (member('B', 100), 200), (member('B', 101), 0),
            (member('B'), 0), (member('C', 1), 0),
        ]
        for level, contributes in ((A, True), (7, True), (8, True), (B, False), (REGIONAL, False)):
            self.event.level = {'oris_id': level}
            settlement = self.settle(self.cost('ACCOMMODATION', 3500))
            for entry, club in entries:
                with self.subTest(level=level, licence=entry.account.licence):
                    self.assertEqual(self.club_and_member(settlement, entry, 'costs-0')[0], club if contributes else 0)

    def test_licence_is_the_one_of_the_sport_of_the_race(self):
        entry = self.make_entry('H21', licence='C')
        self.get_registered_users.return_value = [mock.Mock(registration_number=entry.account.registration_number, licence='E')]
        for level, discipline, club in ((CHAMPIONSHIP, 2, 400), (CHAMPIONSHIP, 5, 300), (A, 2, 0)):
            self.event.level, self.event.discipline, self.event.sport = {'oris_id': level}, {'oris_id': discipline}, {'oris_id': 3}
            with self.subTest(level=level, discipline=discipline):
                settlement = self.settle(self.cost('ACCOMMODATION', 500))
                self.assertEqual(self.club_and_member(settlement, entry, 'costs-0')[0], club)
        self.assertEqual(self.get_registered_users.call_args[1]['sport'], 3)

    def test_outage_of_oris_uses_the_stored_licence(self):
        entry = self.make_entry(licence='A')
        self.event.level = {'oris_id': A}
        self.get_registered_users.side_effect = requests.ConnectionError
        settlement = self.settle(self.cost('ACCOMMODATION', 500))
        self.assertEqual(self.club_and_member(settlement, entry, 'costs-0'), (300, 200))

    def test_late_entry_is_paid_by_the_member(self):
        adult, child = self.make_entry(fee=150), self.make_entry('H12', 15, fee=150)
        settlement = self.settle()
        for entry, fee in ((adult, (50, 50)), (child, (100, 0))):
            self.assertEqual(self.club_and_member(settlement, entry, 'fee'), fee)
            self.assertEqual(self.club_and_member(settlement, entry, 'late'), (0, 50))

    def test_relays_and_our_races_are_free(self):
        entry = self.make_entry(born_year=21)
        self.event.discipline = {'oris_id': 5}
        self.assertEqual(self.settle().member, 0)
        self.event.discipline, self.event.organizer_1 = {'oris_id': 2}, {'abbr': 'TZL'}
        self.assertEqual(self.club_and_member(self.settle(), entry, 'fee'), (100, 0))

    def test_leader_can_correct_the_kind_of_the_race(self):
        entry = self.make_entry()
        self.event.kind_override = Event.Kind.UNOFFICIAL
        settlement = self.settle(self.cost('TRANSPORT', 100))
        self.assertEqual(self.club_and_member(settlement, entry, 'fee'), (0, 100))
        self.assertEqual(self.club_and_member(settlement, entry, 'costs-0'), (0, 100))

    def test_two_no_shows_a_year_are_tolerated_up_to_14_years(self):
        self.get_event_results.return_value = {'XXX0001': SimpleNamespace(time='20:00')}
        child = self.make_entry('H12', 13).account  # 14 years
        others = [self.make_entry('H12', 12).account, self.make_entry('H40', 75).account, self.make_entry('HDR', 21).account]

        def no_show(account, day, close=True):
            self.event = self.make_event(day=day)
            entry = self.make_entry('H12', event=self.event, account=account)
            settlement = self.settle()
            if close:
                settlement.save(close=True)
            return self.club_and_member(settlement, entry, 'fee')[1]

        self.assertEqual(no_show(child, date(2027, 4, 1), close=False), 0)
        self.assertEqual([no_show(child, date(2027, 4, day)) for day in (2, 3, 4)], [0, 0, 100])
        # Solving the bills of a tolerated race again counts it only once
        self.event = Event.objects.get(date=date(2027, 4, 3))
        self.assertEqual(self.settle().member, 0)
        self.assertEqual(no_show(child, date(2028, 4, 2)), 100)  # 15 years
        for account in others:
            self.assertEqual(no_show(account, date(2027, 6, 1)), 100)

    def test_override_stays_between_zero_and_the_price(self):
        entry = self.make_entry()
        for amount, expected in ((30, (30, 70)), (500, (100, 0)), (-5, (0, 100))):
            settlement = self.settle(overrides={(entry.pk, 'fee'): Decimal(amount)})
            self.assertEqual(self.club_and_member(settlement, entry, 'fee'), expected)

    def test_split_adds_up(self):
        self.assertEqual(split_equally(100, 3), [34, 33, 33])
        self.assertEqual(split_equally(1, 3), [1, 0, 0])

    def test_foreign_currency(self):
        service = {'Service': {'ID': 1, 'NameCZ': 'Tričko'}, 'TotalFee': '10'}
        entry = self.make_entry(services=[service])
        self.event.exchange_rate = Decimal('25.1')
        cost = self.cost('TRANSPORT', 300)
        cost.save()
        settlement = self.settle(cost)
        self.assertEqual(self.club_and_member(settlement, entry, 'fee'), (1255, 1255))
        self.assertEqual(self.club_and_member(settlement, entry, 'service-1'), (0, 251))
        self.assertEqual(self.club_and_member(settlement, entry, 'costs-0'), (300, 0))
        self.assertEqual(settlement.oris_total, 110)
        settlement.save(close=True)
        self.assertEqual(Entry.objects.get().debt, Decimal(60))


class BasePageTestCase(SettlementTestCase):

    def setUp(self):
        super().setUp()
        self.get_event_results.side_effect = lambda _id: {
            entry.account.registration_number: SimpleNamespace(time='1:00') for entry in Entry.objects.select_related('account')
        }
        for name in ('send_debts_payment_info_email', 'send_entry_rights_removed_info_email', 'remove_entry_rights_in_oris'):
            patcher = mock.patch.object(Account, name)
            patcher.start()
            self.addCleanup(patcher.stop)
        shirt = {'Service': {'ID': 5, 'NameCZ': 'Tričko'}, 'TotalFee': '350'}
        self.adult = self.make_entry(services=[shirt])
        self.child = self.make_entry('H12', 15)
        for entry in (self.adult, self.child):
            entry.transactions.create(account=entry.account, amount=-50, purpose='ENTRY', is_future=True, author_name='System')
        self.adult.transactions.create(
            account=self.adult.account, amount=-350, purpose='ENTRY_OTHER', is_future=True, author_name='System', note='Tričko'
        )
        self.url = reverse('events:bills', args=[self.event.pk, self.leader.leader_key])

    def data(self, *costs, kind='B', initial=0, **extra):
        data = {'kind_override': kind, 'costs-TOTAL_FORMS': len(costs), 'costs-INITIAL_FORMS': initial}
        for i, cost in enumerate(costs):
            defaults = {
                'name': '', 'contribution': 'RULES', 'nights': '1', 'is_in_beds': 'on',
                'entries': [self.adult.pk, self.child.pk],
            }
            data.update({f'costs-{i}-{name}': value for name, value in {**defaults, **cost}.items()})
        return {**data, **extra}

    BUS = {'kind': 'TRANSPORT', 'name': 'Autobus', 'total': '500'}
    DINNER = {'kind': 'FOOD', 'name': 'Večeře', 'total': '301'}

    def amounts(self, entry):
        return {(t.purpose, t.note): int(t.amount) for t in entry.transactions.all()}


class PageTestCase(BasePageTestCase):

    def test_closing_charges_only_the_part_of_the_member(self):
        future_ids = set(self.adult.transactions.values_list('pk', flat=True))
        response = self.client.post(self.url, self.data(self.BUS, self.DINNER, **{f'note__{self.child.pk}': 'Díky za pomoc'}))
        self.assertRedirects(response, reverse('events:bills_success', args=[self.event.pk, self.leader.leader_key]))

        self.assertEqual(self.amounts(self.adult), {('ENTRY', ''): -50, ('ENTRY_OTHER', 'Tričko'): -350, ('ENTRY_OTHER', 'Večeře'): -150})
        self.assertEqual(self.amounts(self.child), {('ENTRY', 'Díky za pomoc'): 0, ('ENTRY_OTHER', 'Večeře'): -151})
        self.assertTrue(future_ids < set(self.adult.transactions.values_list('pk', flat=True)))
        self.assertFalse(Transaction.objects.filter(is_future=True).exists())
        self.assertEqual(int(Account.objects.get(pk=self.adult.account_id).balance), -550)

        self.event.refresh_from_db()
        self.assertTrue(self.event.bills_solved)
        support = self.child.account.race_support
        self.assertEqual((support['year'], int(support['club']), int(support['member'])), (2027, 350, 151))
        self.assertEqual([kind['name'] for kind in support['kinds']], ['Startovné', 'Doprava', 'Strava'])

    def test_correction_does_not_charge_twice(self):
        self.client.post(self.url, self.data(self.BUS, self.DINNER))
        bus, dinner = SharedCost.objects.all()
        changed = self.data(
            {**self.BUS, 'id': bus.pk, 'DELETE': 'on'}, {**self.DINNER, 'id': dinner.pk, 'total': '200', 'entries': [self.adult.pk]},
            initial=2,
        )
        self.client.post(self.url, changed)
        self.assertEqual(self.amounts(self.adult), {('ENTRY', ''): -50, ('ENTRY_OTHER', 'Tričko'): -350, ('ENTRY_OTHER', 'Večeře'): -200})
        self.assertEqual(self.amounts(self.child), {('ENTRY', ''): 0})
        self.assertEqual(SharedCost.objects.count(), 1)
        self.assertEqual(int(self.child.account.race_support['club']), 100)

    def test_draft_changes_nothing_for_the_members(self):
        overrides = {
            f'club__{self.adult.pk}__costs-0': '100', f'rule__{self.adult.pk}__costs-0': '250',
            f'club__{self.adult.pk}__fee': '50', f'rule__{self.adult.pk}__fee': '50',
        }
        response = self.client.post(self.url, self.data(self.BUS, draft='1', **overrides))
        self.assertRedirects(response, self.url)
        self.assertEqual(self.amounts(self.adult), {('ENTRY', ''): -50, ('ENTRY_OTHER', 'Tričko'): -350})
        self.assertEqual(Transaction.objects.filter(is_future=True).count(), 3)
        self.assertIsNone(self.adult.account.race_support)

        settlement = self.client.get(self.url).context['settlement']
        items = {item.key: item for item in settlement.people[0].items if settlement.people[0].entry == self.adult} or \
            {item.key: item for item in settlement.people[1].items}
        self.assertEqual((items['costs-0'].is_manual, int(items['costs-0'].club)), (True, 100))
        self.assertFalse(items['fee'].is_manual)

    def test_preview_counts_without_saving(self):
        unfinished = {'kind': 'OTHER', 'name': 'Mapy', 'total': ''}
        response = self.client.post(self.url + '?preview=1', self.data(self.BUS, unfinished, kind='UNOFFICIAL'))
        self.assertEqual(response.json()['costs'], {'costs-0': {'from': 250, 'to': 250, 'club': 0, 'member': 500}})
        self.assertIn('Na tomto druhu závodu platí startovné každý sám.', response.json()['people'])
        self.assertFalse(SharedCost.objects.exists() or EntryCost.objects.exists())
        self.event.refresh_from_db()
        self.assertEqual((self.event.kind_override, self.event.bills_solved), ('', False))

    def test_changed_amount_survives_retyping_of_the_total(self):
        name = f'club__{self.adult.pk}__costs-0'
        changed = {name: '100', f'rule__{self.adult.pk}__costs-0': '250'}
        people = self.client.post(self.url + '?preview=1', self.data({**self.BUS, 'total': ''}, **changed)).json()['people']
        self.assertInHTML(f'<input type="hidden" name="{name}" value="100">', people)
        summary = self.client.post(self.url + '?preview=1', self.data(self.BUS, **{name: '100'})).json()['costs']['costs-0']
        self.assertEqual(summary['club'], 350)

    def test_warning_when_oris_wants_another_amount(self):
        warning = 'ale ORIS po klubu chce'
        for total, is_different in ((550, False), (600, True)):
            # What is left to pay does not matter, it is zero after the organizer confirms the payment
            self.get_club_event_balance.return_value = SimpleNamespace(total=Decimal(total), to_be_paid=Decimal(0), currency='CZK')
            self.assertEqual(warning in self.client.get(self.url).content.decode(), is_different)

        Event.objects.update(oris_id=50)
        self.make_entry(event=self.make_event(oris_id=51, oris_multi_parent_id=50), fee=50)
        self.assertNotContains(self.client.get(self.url), warning)

    def test_race_without_entries(self):
        self.event.entries.all().delete()
        self.assertContains(self.client.get(self.url + '?without_results=1'), 'Na závod není nikdo přihlášený')

    def test_invalid_costs_are_not_saved(self):
        for cost in (
            {'kind': 'OTHER', 'total': ''}, {**self.BUS, 'entries': []}, {**self.BUS, 'contribution': 'FIXED'}, {**self.BUS, 'total': '-5'},
        ):
            with self.subTest(cost=cost):
                response = self.client.post(self.url, self.data(cost))
                self.assertContains(response, 'Něco chybí ve společných nákladech')
                self.assertFalse(SharedCost.objects.exists() or EntryCost.objects.exists())

    def test_entries_of_another_race_are_refused(self):
        other = self.make_entry(event=self.make_event())
        self.assertEqual(self.client.post(self.url, self.data({**self.BUS, 'entries': [other.pk]})).status_code, 200)
        self.assertFalse(SharedCost.objects.exists())

    def test_strange_amounts_are_ignored(self):
        for value in ('NaN', 'Infinity', 'abc', '', '1e999999', '9' * 40):
            with self.subTest(value=value):
                extra = {f'club__{self.adult.pk}__fee': value, f'rule__{self.adult.pk}__fee': '50', 'club__x__fee': '1', 'club____': '2'}
                self.assertEqual(self.client.post(self.url + '?preview=1', self.data(**extra)).status_code, 200)

    def test_page_needs_a_key_of_a_leader(self):
        url = reverse('events:bills', args=[self.event.pk, uuid.uuid4()])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url, self.data(self.BUS)).status_code, 404)
        self.assertFalse(SharedCost.objects.exists())

    def test_results_are_not_asked_for_after_every_change(self):
        for _ in range(3):
            self.client.post(self.url + '?preview=1', self.data(self.BUS))
        self.assertEqual(self.get_event_results.call_count, 1)

    def test_kind_of_the_race_is_saved_only_when_it_differs_from_oris(self):
        for kind, saved in (('A', 'A'), ('B', '')):
            self.client.post(self.url, self.data(kind=kind))
            self.event.refresh_from_db()
            self.assertEqual(self.event.kind_override, saved)

    def test_member_and_committee_see_the_contribution(self):
        self.client.post(self.url, self.data(self.BUS))
        page = self.client.get(reverse('accounts:transactions', args=[self.child.account.key]))
        self.assertContains(page, 'V roce 2027 na tebe klub přispěl')
        self.assertContains(page, 'Autobus')

        list_url = reverse('accounts:race_support')
        self.assertEqual(self.client.get(list_url).status_code, 302)
        self.client.force_login(baker.make(Account, is_superuser=True, registration_number='TZL9999'))
        response = self.client.get(list_url, {'year': 'x'})
        self.assertEqual((response.context['year'], int(response.context['club']), int(response.context['paid'])), (2027, 650, 400))


class YearEndRankingTestCase(TestCase):

    def test_better_position_of_december_31_is_kept(self):
        accounts = [baker.make(Account, registration_number=number) for number in ('TZL7501', 'TZL7502', 'TZL7553', 'TZL7504')]
        rankings = {
            (oris_choices.RANKING_FOREST, Gender.MALE): {'TZL7501': 57, 'TZL7502': 140, 'ABC7501': 1},
            (oris_choices.RANKING_SPRINT, Gender.MALE): {'TZL7501': 80, 'TZL7502': 99},
            (oris_choices.RANKING_SPRINT, Gender.FEMALE): {'TZL7553': 12},
        }

        def get_ranking(gender, date_, rank_type):
            return [
                mock.Mock(registration_number=number, index=index)
                for number, index in rankings.get((rank_type, gender), {}).items()
            ]

        with mock.patch(CLIENT + 'get_ranking', side_effect=get_ranking):
            RankingCommand.save_year_end_ranking(date(2026, 11, 30))
            self.assertFalse(YearEndRanking.objects.exists())
            for _ in range(2):
                RankingCommand.save_year_end_ranking(date(2026, 12, 31))
        self.assertEqual(
            set(YearEndRanking.objects.values_list('account', 'year', 'position')),
            {(accounts[0].pk, 2026, 57), (accounts[1].pk, 2026, 99), (accounts[2].pk, 2026, 12)},
        )
