from datetime import date
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from freezegun import freeze_time
from model_bakery import baker

from orienteering_accounts.account.models import Account, MembershipSeason, Permission
from orienteering_accounts.sections.models import Section, SectionChoice
from orienteering_accounts.sections.plan import get_current_year, get_overview, get_plans

OB, MTBO, LOB, TRAIL = Section


@freeze_time('2027-01-20 10:00:00')
@override_settings(CLUB_ID=183, PROJECT_DOMAIN='is.example.cz')
class SectionsTestCase(TestCase):

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.season = MembershipSeason.objects.update_or_create(year=2027, defaults={
            'extra_section_fee_youth': 100, 'extra_section_fee_ob_mtbo': 300, 'extra_section_fee_other': 200,
            'payment_deadline': date(2027, 2, 15), 'emails_from': date(2027, 1, 1), 'youth_fee': 5500, 'adult_fee': 3000,
        })[0]
        self.period = baker.make('account.PaymentPeriod', date_from=date(2027, 1, 1), date_to=date(2028, 2, 29))
        self.registrations = {}
        patcher = mock.patch('orienteering_accounts.oris.client.ORISClient.get_registered_users', side_effect=self._registered)
        self.oris = patcher.start()
        self.addCleanup(patcher.stop)

        self.parent = self._member(1, 'Adam', born_year=80, email='a@example.cz', last_year=[OB, LOB])
        self.child = self._member(2, 'Bára', born_year=15, email='a@example.cz', last_year=[OB, MTBO])
        self.biker = self._member(3, 'Cyril', last_year=[MTBO], email='c@example.cz')
        self.newcomer = self._member(4, 'Dan', email='d@example.cz')

    def _member(self, oris_id, last_name, last_year=(), paid=False, codes=(), **kwargs):
        role = baker.make('account.Role')
        for code in codes:
            role.permissions.add(Permission.objects.get_or_create(code=code, defaults={'name': code})[0])
        account = baker.make(Account, oris_id=oris_id, registration_number=f'TZL000{oris_id}', last_name=last_name, email2='',
                             role=role, **{'born_year': 80, **kwargs})
        for section in last_year:
            self.registrations.setdefault((2026, section), []).append(oris_id)
        if paid:
            self._pay(account)
        return account

    def _pay(self, account):
        baker.make('account.Transaction', account=account, purpose='CLUB_MEMBERSHIP', period=self.period, amount=1)

    def _registered(self, year, sport, club_id):
        self.assertEqual(club_id, 183)
        return [mock.Mock(oris_id=oris_id) for oris_id in self.registrations.get((year, sport), [])]

    def _plan(self, account):
        return get_plans([account], 2027)[0][0]

    def _choose(self, *accounts, url=None, **data):
        return self.client.post(url or reverse('sections:mine'), {
            f'account-{account.pk}-sections': [section.value for section in sections] for account, sections in accounts
        })

    def test_next_year_starts_in_december(self):
        self.assertEqual([get_current_year(date(2026, 11, 30)), get_current_year(date(2026, 12, 1))], [2026, 2027])

    def test_same_as_last_year_until_chosen(self):
        self.assertEqual(self._plan(self.parent).sections, [OB, LOB])
        self.assertTrue(self._plan(self.biker).is_only_mtbo)
        self.assertTrue(self._plan(self.newcomer).is_unknown)

        SectionChoice.objects.create(account=self.parent, year=2027, sections=[MTBO])
        SectionChoice.objects.create(account=self.biker, year=2026, sections=[OB])  # another year
        self.assertEqual(self._plan(self.parent).sections, [MTBO])
        self.assertEqual(self._plan(self.biker).sections, [MTBO])

    def test_fee_of_the_other_sections(self):
        self.assertEqual((self._plan(self.parent).extra_fee, self._plan(self.child).extra_fee), (200, 100))
        self.assertEqual(self._plan(self.biker).extra_fee, 0)

    def test_parent_chooses_for_the_family(self):
        self.client.force_login(self.parent)
        response = self.client.get(reverse('sections:mine'))
        self.assertEqual([form.plan.account for form in response.context['forms']], [self.parent, self.child])
        self.assertContains(response, 'Zatím to není potvrzené')

        self._choose((self.parent, []), (self.child, [MTBO]), (self.biker, [OB]))
        choices = {choice.account: choice.sections for choice in SectionChoice.objects.all()}
        self.assertEqual(choices, {self.parent: [], self.child: [MTBO]})  # not the stranger
        self.assertFalse(self._plan(self.parent).is_unknown)
        self.assertNotContains(self.client.get(reverse('sections:mine')), 'Zatím to není potvrzené')

    def test_registered_section_stays(self):
        self.registrations[2027, OB] = [self.biker.oris_id]
        self.client.force_login(self.biker)
        self._choose((self.biker, [MTBO]))
        self.assertEqual(SectionChoice.objects.get().sections, [OB, MTBO])
        self.assertEqual((self._plan(self.biker).missing, self._plan(self.biker).registered_text), ([MTBO], 'OB'))

    def test_overview(self):
        self._pay(self.child)
        self.registrations[2027, OB] = [self.child.oris_id]
        overview = get_overview(2027)
        self.assertEqual(
            [(section, [plan.account for plan in plans]) for section, plans in overview.to_register],
            [(OB, []), (MTBO, [self.child]), (LOB, []), (TRAIL, [])])
        self.assertEqual([plan.account for plan in overview.unpaid], [self.parent, self.biker])
        self.assertEqual([plan.account for plan in overview.unknown], [self.newcomer])
        self.assertEqual([plan.account for plan in overview.only_mtbo], [self.biker])

    def test_permissions(self):
        overview, other = reverse('sections:overview'), reverse('sections:account', args=[self.biker.pk])
        self.assertEqual(self.client.get(reverse('sections:mine')).status_code, 302)
        self.client.force_login(self.parent)
        for response in (self.client.get(overview), self.client.get(other), self._choose((self.biker, [OB]), url=other)):
            self.assertEqual(response.status_code, 403)
        self.assertFalse(SectionChoice.objects.exists())

        admin = self._member(9, 'Správce', email='s@example.cz', codes=['view_account', 'edit_account'])
        self.client.force_login(admin)
        self.assertContains(self.client.get(overview), 'Cyril')
        self._choose((self.biker, [OB]), url=other)
        choice = SectionChoice.objects.get()
        self.assertEqual((choice.account, choice.sections, choice.chosen_by), (self.biker, [OB], admin))

    def test_outage_of_oris_is_not_an_empty_list(self):
        for change in ({'side_effect': OSError}, {'side_effect': None, 'return_value': []}):
            self.oris.configure_mock(**change)
            cache.clear()
            self.assertIsNone(get_overview(2027))
            calls = self.oris.call_count
            self.client.force_login(self.parent)
            self.assertContains(self.client.get(reverse('sections:mine')), 'ORIS teď neodpovídá')
            self._choose((self.parent, [OB]), (self.child, []))
            self.assertFalse(SectionChoice.objects.exists())
            email = self.parent.render_payment_info_email(self.season)
            self.assertNotIn('Podle loňska', email)
            self.assertIn('Jedna sekce', email)
            # Hundreds of e-mails must not wait for ORIS one after another
            self.assertEqual(self.oris.call_count, calls)

    def test_payment_email_names_the_sections(self):
        email = self.biker.render_payment_info_email(self.season)
        self.assertIn('Podle loňska to bude <strong>MTBO</strong>', email)
        self.assertIn('https://is.example.cz/sections/mine/', email)
        self.assertIn('Zatím nevíme, do které sekce', self.newcomer.render_payment_info_email(self.season))
        SectionChoice.objects.create(account=self.biker, year=2027, sections=[])
        self.assertIn('do žádné sekce registrovat nebudeme', self.biker.render_payment_info_email(self.season))
