from datetime import date
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace
from unittest import mock

from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from freezegun import freeze_time
from model_bakery import baker

from orienteering_accounts.account.membership import process_club_membership
from orienteering_accounts.account.models import Account, MembershipEmail, MembershipSeason, PaymentPeriod, Transaction
from orienteering_accounts.entry.models import Entry
from orienteering_accounts.event.models import Event

Kind = PaymentPeriod.Kind


def make_account(number, born_year, **kwargs):
    defaults = dict(email=f'{number}@example.com', email2='', is_active=True)
    return baker.make('account.Account', registration_number=f'TZL{number}', born_year=born_year, **{**defaults, **kwargs})


def pay(account, period, amount=1):
    return Transaction.objects.create(
        account=account, period=period, amount=amount, purpose=Transaction.TransactionPurpose.CLUB_MEMBERSHIP
    )


def get_period(year, kind=Kind.FULL):
    PaymentPeriod.ensure_for_year(year)
    return PaymentPeriod.objects.get(year=year, kind=kind)


class PaymentPeriodTestCase(TestCase):

    def _dates(self, year):
        return {p.kind: (p.date_from, p.date_to) for p in PaymentPeriod.objects.filter(year=year)}

    def test_three_periods_are_created_once(self):
        self.assertEqual(len(PaymentPeriod.ensure_for_year(2027)), 3)
        self.assertEqual(PaymentPeriod.ensure_for_year(2027), [])
        self.assertEqual(self._dates(2027), {
            'FULL': (date(2027, 1, 1), date(2028, 2, 29)),  # 2028 is a leap year
            'FIRST_HALF': (date(2027, 1, 1), date(2027, 7, 31)),
            'SECOND_HALF': (date(2027, 8, 1), date(2028, 2, 29)),
        })

    def test_common_year_ends_on_28_february(self):
        PaymentPeriod.ensure_for_year(2028)
        self.assertEqual(self._dates(2028)['FULL'], (date(2028, 1, 1), date(2029, 2, 28)))

    def test_years_with_manual_periods_are_left_alone(self):
        self.assertEqual(PaymentPeriod.ensure_for_year(2026), [])

    def test_edited_period_is_not_created_again(self):
        period = get_period(2027)
        period.date_to = date(2028, 3, 15)
        period.save()
        self.assertEqual(PaymentPeriod.ensure_for_year(2027), [])

    def test_rights_last_until_the_end_of_february(self):
        account = make_account('0001', 0)
        pay(account, get_period(2027))

        for day, expected in (('2028-01-01', []), ('2028-02-29', []), ('2028-03-01', [account])):
            with self.subTest(day=day), freeze_time(day):
                self.assertEqual(list(Account.get_accounts_to_remove_entry_rights_in_oris()), expected)


class FirstNewYearTestCase(TestCase):

    def test_members_paid_for_2026_keep_rights_until_the_end_of_february(self):
        paid, unpaid = make_account('0001', 0), make_account('0002', 0)
        pay(paid, PaymentPeriod.objects.create(date_from=date(2026, 1, 1), date_to=date(2027, 2, 28)))

        for day, expected in (('2027-01-01', [unpaid]), ('2027-02-28', [unpaid]), ('2027-03-01', [paid, unpaid])):
            with self.subTest(day=day), freeze_time(day):
                accounts = sorted(Account.get_accounts_to_remove_entry_rights_in_oris(), key=lambda account: account.pk)
                self.assertEqual(accounts, expected)


class PaymentToPeriodTestCase(TestCase):

    def _pay_by_bank(self, account, year, amount):
        remittance = SimpleNamespace(unstructured='', originatorMessage='')
        details = SimpleNamespace(relatedParties=SimpleNamespace(counterParty=None), remittanceInformation=remittance)
        bank_transaction = mock.Mock(
            entryReference=f'{account.pk}-{year}-{amount}-{Transaction.objects.count()}',
            variable_symbol=f'{year}{account.registration_number[3:]}',
            valueDate='2027-01-05T12:00:00+01:00',
            amount=SimpleNamespace(value=float(amount)),
            entryDetails=SimpleNamespace(transactionDetails=details),
            dict=lambda: {},
        )
        Account.process_bank_transaction(bank_transaction, PaymentPeriod.get_last_period())
        return account.transactions.order_by('-pk').first().period

    @freeze_time('2027-01-20')
    def test_full_payment(self):
        for number, born_year, amount in (('0801', 10, 5500), ('0802', 10, 5300), ('0001', 0, 3000), ('0002', 0, 1500)):
            with self.subTest(amount=amount):
                account = make_account(number, born_year, is_inactive_member=amount == 1500)
                period = self._pay_by_bank(account, 2027, amount)
                self.assertEqual((period.year, period.kind), (2027, Kind.FULL))

    def test_two_halves(self):
        account = make_account('0801', 10)
        with freeze_time('2027-02-01'):
            self.assertEqual(self._pay_by_bank(account, 2027, 2750).kind, Kind.FIRST_HALF)
            self.assertTrue(account.owes_second_half(2027))
        with freeze_time('2027-07-20'):
            self.assertEqual(self._pay_by_bank(account, 2027, 2750).kind, Kind.SECOND_HALF)
            self.assertFalse(account.owes_second_half(2027))

    @freeze_time('2027-02-01')
    def test_half_or_everything(self):
        cases = [
            # born, amount, period
            (10, 2750, Kind.FIRST_HALF), (10, 2800, Kind.FIRST_HALF), (10, 4900, Kind.FULL), (10, 6000, Kind.FULL),
            (20, 500, Kind.FULL),  # small children pay once a year
        ]
        for number, (born_year, amount, kind) in enumerate(cases, start=1001):
            with self.subTest(born_year=born_year, amount=amount):
                self.assertEqual(self._pay_by_bank(make_account(number, born_year), 2027, amount).kind, kind)

    @freeze_time('2027-02-01')
    def test_low_payment_waits_for_the_treasurer(self):
        # A small child, a child, an active adult who paid the inactive fee
        for number, born_year, amount in (('0801', 20, 499), ('0802', 10, 2650), ('0001', 0, 1500)):
            with self.subTest(amount=amount):
                self.assertIsNone(self._pay_by_bank(make_account(number, born_year), 2027, amount))

    @freeze_time('2027-09-10')
    def test_new_member_in_autumn_pays_the_second_half(self):
        self.assertEqual(self._pay_by_bank(make_account('0801', 10), 2027, 2750).kind, Kind.SECOND_HALF)

    @freeze_time('2026-12-28')
    def test_payment_for_the_next_year_in_december(self):
        self.assertEqual(self._pay_by_bank(make_account('0001', 0), 2027, 3000).year, 2027)

    @freeze_time('2027-01-20')
    def test_old_variable_symbol(self):
        manual = PaymentPeriod.objects.create(date_from=date(2026, 1, 1), date_to=date(2027, 2, 28))
        paid, debtor = make_account('0001', 0), make_account('0002', 0)
        pay(paid, manual)
        self.assertEqual(self._pay_by_bank(paid, 2026, 3000).year, 2027)
        self.assertEqual(self._pay_by_bank(debtor, 2026, 2000), manual)


class SeasonTestCase(TestCase):

    def test_fee_by_age_and_season(self):
        cases = [
            # born, 2026, 2027
            (6, 5000, 3000), (7, 5000, 3000), (8, 5000, 3000), (9, 5000, 5500), (19, 5000, 5500), (20, 5000, 500), (75, 2000, 3000),
        ]
        for born_year, fee_2026, fee_2027 in cases:
            for today in ('2026-12-28', '2027-01-10'):  # the season decides, not today's date
                with self.subTest(born_year=born_year, today=today), freeze_time(today):
                    account = Account(born_year=born_year)
                    self.assertEqual(account.get_membership_fee(2026), fee_2026)
                    self.assertEqual(account.get_membership_fee(2027), fee_2027)

    def test_inactive_adult(self):
        self.assertEqual(Account(born_year=75, is_inactive_member=True).get_membership_fee(2027), 1500)
        self.assertEqual(Account(born_year=75, is_inactive_member=True).get_membership_fee(2026), 2000)
        self.assertEqual(Account(born_year=15, is_inactive_member=True).get_membership_fee(2027), 5500)

    def test_new_year_is_a_switched_off_copy(self):
        MembershipSeason.objects.filter(year=2027).update(emails_enabled=True, payment_deadline=date(2027, 2, 28))
        season, created = MembershipSeason.ensure_for_year(2028)
        self.assertTrue(created)
        self.assertEqual((season.youth_fee, season.payment_deadline, season.emails_from),
                         (5500, date(2028, 2, 29), date(2028, 1, 4)))
        self.assertFalse(season.emails_enabled)
        self.assertEqual(MembershipSeason.objects.filter(year=2027, emails_enabled=True).count(), 1)
        self.assertFalse(MembershipSeason.ensure_for_year(2028)[1])

    def test_club_pays_part_of_the_entry_fee(self):
        cases = [
            # born, inactive, 2026, 2027
            (10, False, 0, 0), (20, False, 0, 100), (7, False, 0, 50), (75, False, 50, 50), (75, True, 50, 100),
        ]
        for born_year, inactive, *expected in cases:
            account = Account(born_year=born_year, is_inactive_member=inactive, registration_number='TZL0001')
            for year, fee in zip((2026, 2027), expected):
                event = mock.Mock(date=date(year, 5, 1), is_relay=False, is_multi_stage=False, is_stage=False, is_without_club_contribution=False, organizer_1={})
                event.get_category_fee.return_value = Decimal(100)
                entry = mock.Mock(event=event, account=account, fee=100)
                with self.subTest(born_year=born_year, inactive=inactive, year=year), freeze_time('2027-01-10'):
                    self.assertEqual(Entry.get_feed_after_club_discount(entry), fee)

    def test_everybody_pays_the_whole_entry_fee_outside_the_rankings(self):
        for level, *expected in ((6, 100, 100), (13, 100, 100), (18, 100, 100), (4, 0, 50)):  # 4 = regional ranking
            for account, fee in zip((Account(born_year=15), Account(born_year=75)), expected):
                event = Event(date=date(2027, 1, 16), level={'oris_id': level}, discipline={'oris_id': 2}, organizer_1={})
                entry = Entry(event=event, account=account, fee=100)
                with self.subTest(level=level, born_year=account.born_year), \
                        mock.patch.object(Event, 'get_category_fee', return_value=Decimal(100)):
                    self.assertEqual(entry.fee_after_club_discount_future, fee)


@override_settings(ACCOUNT_CREATED_EMAILS_SEND_TO=['admin@example.com'], EMAIL_SKIP_REGISTRATION_NUMBERS=['TZL9999'])
class MembershipEmailsTestCase(TestCase):

    def setUp(self):
        MembershipSeason.objects.filter(year=2027).update(emails_enabled=True)
        self.child = make_account('0801', 10)

    def _run(self, day):
        mail.outbox.clear()
        with freeze_time(f'{day} 08:00:00'):
            process_club_membership()
        return [(message.to[0], message.subject) for message in mail.outbox]

    def test_request_and_reminder_are_sent_once(self):
        self.assertEqual(self._run('2027-01-03'), [])
        [(to, subject)] = self._run('2027-01-04')
        self.assertEqual(to, '0801@example.com')
        self.assertTrue(subject.startswith('Platba oddílových příspěvků 2027'))
        self.assertEqual(self._run('2027-01-04'), [])
        self.assertEqual(self._run('2027-02-07'), [])
        [(to, subject)] = self._run('2027-02-08')
        self.assertTrue(subject.startswith('Připomínka'))
        self.assertEqual(self._run('2027-02-09'), [])
        self.assertEqual(self._run('2027-02-16'), [])

    def test_who_gets_nothing(self):
        pay(self.child, get_period(2027))
        make_account('9999', 0)  # on the skip list
        make_account('0002', 0, is_active=False)
        make_account('0003', 0, email=None)
        self.assertEqual(self._run('2027-01-04'), [])

    def test_small_child_without_its_own_fee_gets_nothing(self):
        make_account('2001', 20)
        MembershipSeason.objects.filter(year=2027).update(small_child_fee=None)
        self.assertEqual([to for to, _ in self._run('2027-01-04')], ['0801@example.com'])

    def test_no_request_after_the_deadline(self):
        self.assertEqual(self._run('2027-02-16'), [])

    def test_late_request_is_not_followed_by_a_reminder_at_once(self):
        self.assertEqual(len(self._run('2027-02-10')), 1)
        self.assertEqual(self._run('2027-02-11'), [])

    def test_second_half(self):
        pay(self.child, get_period(2027, Kind.FIRST_HALF))
        self.assertEqual(self._run('2027-06-30'), [])
        [(to, subject)] = self._run('2027-07-01')
        self.assertIn('druhé pololetí', subject)
        self.assertIn('2750', mail.outbox[0].body)
        self.assertIn('20270801', mail.outbox[0].body)
        self.assertEqual(self._run('2027-07-02'), [])

    def test_nothing_is_sent_until_switched_on(self):
        MembershipSeason.objects.update(emails_enabled=False)
        self.assertEqual(self._run('2027-01-04'), [])

    def test_failed_email_is_tried_again(self):
        with mock.patch.object(Account, 'send_payment_info_email', side_effect=OSError), self.assertLogs(level='ERROR'):
            self._run('2027-01-04')
        self.assertFalse(MembershipEmail.objects.exists())
        self.assertEqual(len(self._run('2027-01-05')), 1)

    def test_dry_run_changes_nothing(self):
        out = StringIO()
        with freeze_time('2027-01-04'):
            call_command('process_club_membership', '--dry-run', stdout=out)
        self.assertIn('TZL0801', out.getvalue())
        self.assertEqual((mail.outbox, MembershipEmail.objects.count(), PaymentPeriod.objects.count()), ([], 0, 0))

    def test_new_year_prepares_everything_and_tells_the_admin(self):
        [(to, subject)] = self._run('2028-01-01')
        self.assertEqual(to, 'admin@example.com')
        self.assertEqual(PaymentPeriod.objects.filter(year=2028).count(), 3)
        self.assertEqual(self._run('2028-01-10'), [])  # members wait until the amounts are checked

    def test_text(self):
        make_account('2001', 20)
        make_account('7501', 75)
        make_account('7502', 75, is_inactive_member=True)
        self._run('2027-01-04')
        body = {message.to[0]: message.body for message in mail.outbox}
        for text in ('ročníky 2009–2019', '15. 2. 2027', '1. 3. 2027', 'Částka: 5500', '20270801', '2750'):
            self.assertIn(text, body['0801@example.com'])
        self.assertIn('Částka: 3000', body['7501@example.com'])
        self.assertIn('Částka: 1500', body['7502@example.com'])
        self.assertIn('za 1500 Kč', body['7501@example.com'])
        self.assertIn('neaktivního člena', body['7502@example.com'])
        for text in ('Částka: 500 Kč', 'ročník 2020 a mladší', 'stojí 250 Kč'):
            self.assertIn(text, body['2001@example.com'])
        self.assertIn('LOB nebo Trail-O: 250 Kč', body['0801@example.com'])
        self.assertIn('nadvakrát', body['0801@example.com'])
        self.assertNotIn('nadvakrát', body['2001@example.com'])
        self.assertIn('platí celé samy', body['2001@example.com'])
        self.assertNotIn('platí celé samy', body['0801@example.com'])
        for text in body.values():
            self.assertNotIn('slev', text)
            self.assertNotIn('2026', text)


class SeasonViewsTestCase(TestCase):

    def setUp(self):
        self.season = MembershipSeason.objects.get(year=2027)
        self.urls = [
            reverse('accounts:season:list'), reverse('accounts:season:add'),
            reverse('accounts:season:edit', args=[self.season.pk]),
        ] + [reverse('accounts:season:preview', args=[self.season.pk, member]) for member in ('small', 'youth', 'adult', 'inactive')]

    def _login(self, *permissions):
        role = baker.make('account.Role', name='Test')
        role.permissions.set([baker.make('account.Permission', code=code) for code in permissions])
        self.client.force_login(make_account('0001', 0, role=role))

    def test_members_have_no_access(self):
        self._login()
        for url in self.urls:
            with self.subTest(url=url):
                self.assertIn(self.client.get(url).status_code, (302, 403))

    def test_admin_sees_the_pages(self):
        self._login('view_payment_period', 'edit_payment_period')
        for url, text in zip(self.urls, ('5500', 'emails_enabled', '2027-02-15', '500&nbsp;Kč', '5500&nbsp;Kč', '3000&nbsp;Kč', '1500&nbsp;Kč')):
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), text)

    def test_dates_must_be_in_the_season(self):
        self._login('edit_payment_period')
        response = self.client.post(self.urls[2], {
            'year': 2027, 'youth_max_age': 18, 'full_fee_from_age': 8, 'youth_fee': 5500, 'adult_fee': 3000,
            'extra_section_fee_youth': 0, 'extra_section_fee_ob_mtbo': 0,
            'extra_section_fee_other': 0, 'payment_deadline': '2027-02-15', 'emails_from': '2026-12-22',
        })
        self.assertEqual(list(response.context['form'].errors), ['emails_from'])
