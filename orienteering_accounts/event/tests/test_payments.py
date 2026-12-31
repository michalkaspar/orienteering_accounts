from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlparse

import requests
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from model_bakery import baker

from orienteering_accounts.account.models import Account, BankTransaction
from orienteering_accounts.event.models import Event, EventPayment
from orienteering_accounts.event.payments import get_debts, match_payments, normalize_account, normalize_symbol, update_balances

CLIENT = 'orienteering_accounts.event.payments.ORISClient.'
ACCOUNT = '2500695784/2010'


class PaymentsTestCase(TestCase):

    def setUp(self):
        self.today = timezone.localdate()

    def race(self, total=1000, paid=0, vs='1013', account=ACCOUNT, days=-10, **kwargs):
        defaults = dict(
            handled=True, date=self.today + timedelta(days=days), entry_date_1=timezone.now() - timedelta(days=30),
            entry_bank_account=account, balance_total=total, balance_paid=paid, balance_vs=vs, balance_synced_at=timezone.now(),
            organizer_1={'abbr': 'XXX', 'name': 'X'}, currency='CZK',
        )
        return baker.make(Event, **{**defaults, **kwargs})

    def bank(self, amount, vs='1013', account=ACCOUNT, days=-12):
        number, _slash, code = (account or '/').partition('/')
        return baker.make(
            BankTransaction, amount=amount, date=timezone.now() + timedelta(days=days),
            transaction_data={'entryDetails': {'transactionDetails': {
                'relatedParties': {'counterParty': {
                    'name': 'Oddíl', 'account': {'accountNumber': number}, 'organisationIdentification': {'bankCode': code},
                }},
                'remittanceInformation': {'creditorReferenceInformation': {'variable': vs}} if vs else None,
            }}},
        )

    def debt(self, event):
        return get_debts(Event.objects.filter(pk=event.pk))[0]


class MatchingTestCase(PaymentsTestCase):

    def assert_match(self, is_matched, race, bank):
        match_payments()
        payments = [(p.event, p.bank_transaction, p.amount) for p in EventPayment.objects.all()]
        self.assertEqual(payments, [(race, bank, -bank.amount)] if is_matched else [])
        EventPayment.objects.all().delete(), race.delete(), bank.delete()

    def test_two_of_symbol_account_and_amount_have_to_agree(self):
        for is_matched, bank in (
            (True, dict(amount=-1000)), (True, dict(amount=-950)), (True, dict(amount=-1000, vs=None)),
            (True, dict(amount=-1000, account='111/0100')), (True, dict(amount=-1000, vs='0001013', account=None)),
            (False, dict(amount=-950, vs='5')), (False, dict(amount=-950, account='111/0100')), (False, dict(amount=-1000, vs='5', account=None)),
            (False, dict(amount=1000)), (False, dict(amount=-1000, days=-150)), (False, dict(amount=-1000, days=130)),
        ):
            with self.subTest(**bank):
                self.assert_match(is_matched, self.race(), self.bank(**bank))

    def test_strange_data_of_the_race(self):
        self.assert_match(True, self.race(vs='', account='1160701329/0800, VS 1909xxxx'), self.bank(-1000, vs=None, account='1160701329/0800'))
        self.assert_match(False, self.race(vs='xxxx1013číslo', account=''), self.bank(-1000))
        self.assert_match(False, self.race(currency='EUR'), self.bank(-1000))

    def test_payment_that_fits_two_races_is_left_to_people(self):
        self.race(), self.race()
        self.bank(-900)
        match_payments()
        self.assertFalse(EventPayment.objects.exists())

        exact = self.race(900)
        match_payments()
        self.assertEqual(EventPayment.objects.get().event, exact)

    def test_two_payments_for_one_race(self):
        race = self.race(1550)
        self.bank(-350, days=-12), self.bank(-1200, days=-9)
        match_payments()
        match_payments()
        debt = self.debt(race)
        self.assertEqual((debt.sent, debt.state, len(debt.payments)), (1550, 'paid', 2))

    def test_removed_payment_does_not_come_back(self):
        race = self.race()
        self.bank(-1000)
        match_payments()
        EventPayment.objects.update(is_removed=True)
        match_payments()
        self.assertEqual(self.debt(race).state, 'unpaid')

    def test_races_billed_together_are_one_debt(self):
        first = self.race(oris_id=10)
        second = self.race(oris_id=11, oris_multi_parent_id=10, days=-9)
        self.bank(-1000)
        match_payments()
        for race in (first, second):
            debt = self.debt(race)
            self.assertEqual((debt.events, debt.total, debt.sent, debt.state), ([first, second], 1000, 1000, 'paid'))

    def test_states(self):
        for sent, total, confirmed, state in (
            (0, 1000, 0, 'unpaid'), (0, 1000, 400, 'unpaid'), (0, 1000, 1000, 'confirmed'), (1000, 1000, 0, 'paid'),
            (900, 1000, 0, 'different'), (900, 1000, 1000, 'confirmed'), (1100, 1000, 1000, 'different'),
        ):
            with self.subTest(sent=sent, confirmed=confirmed):
                race = self.race(total, confirmed)
                if sent:
                    baker.make(EventPayment, event=race, bank_transaction=self.bank(-sent), amount=sent)
                self.assertEqual(self.debt(race).state, state)

    def test_normalization(self):
        self.assertEqual([normalize_symbol(s) for s in ('001013', ' 5 ', 'x1', None)], ['1013', '5', '', ''])
        self.assertEqual(normalize_account('č. ú. 19-0123456789 / 0800'), ('123456789', '0800'))
        self.assertIsNone(normalize_account('IBAN: SK61 8330 0000'))


class BalancesTestCase(PaymentsTestCase):

    def setUp(self):
        super().setUp()
        self.mocks = {}
        for name, value in (
            ('get_event', SimpleNamespace(oris_multi_parent_id=7)),
            ('get_club_event_balance', SimpleNamespace(total=Decimal(500), paid=Decimal(100), payment_vs=None)),
        ):
            patcher = mock.patch(CLIENT + name, return_value=value)
            self.mocks[name] = patcher.start()
            self.addCleanup(patcher.stop)

    def test_first_download(self):
        race = self.race(balance_synced_at=None, balance_total=None)
        update_balances()
        race.refresh_from_db()
        self.assertEqual((race.balance_total, race.balance_paid, race.balance_vs, race.oris_multi_parent_id), (500, 100, '', 7))
        update_balances()
        self.assertEqual(self.mocks['get_club_event_balance'].call_count, 1)

    def test_which_races_are_downloaded(self):
        old = timezone.now() - timedelta(hours=25)
        for count, kwargs in (
            (1, dict(balance_synced_at=old)), (0, dict(balance_synced_at=old, days=-90)), (1, dict(balance_synced_at=None, days=-90)),
            (0, dict(balance_synced_at=None, days=-400)), (0, dict(balance_synced_at=None, handled=False)),
            (0, dict(balance_synced_at=None, cancelled=True)),
            (0, dict(balance_synced_at=None, entry_date_1=timezone.now() + timedelta(days=1))),
        ):
            with self.subTest(**kwargs):
                self.mocks['get_club_event_balance'].reset_mock()
                race = self.race(**kwargs)
                update_balances()
                self.assertEqual(self.mocks['get_club_event_balance'].call_count, count)
                race.delete()

    def test_outage_and_broken_answer(self):
        race = self.race(balance_synced_at=None)
        self.mocks['get_event'].side_effect = requests.ConnectionError
        update_balances()
        race.refresh_from_db()
        self.assertIsNone(race.balance_synced_at)

        # ORIS answered, only this race is wrong
        self.mocks['get_event'].side_effect = requests.RequestException
        update_balances()
        race.refresh_from_db()
        self.assertIsNotNone(race.balance_synced_at)


class PagesTestCase(PaymentsTestCase):

    def setUp(self):
        super().setUp()
        self.url = reverse('events:payments')
        self.admin = baker.make(Account, is_superuser=True, registration_number='TZL9999')
        self.client.force_login(self.admin)

    def test_list(self):
        paid, unpaid = self.race(name='Zaplacený'), self.race(2000, name='Nezaplacený', vs='77')
        self.race(210, 210, name='Slovenský', currency='EUR')
        self.race(0, name='Zadarmo')
        self.bank(-1000)
        match_payments()
        page = self.client.get(self.url)
        for text in (paid.name, unpaid.name, 'Slovenský', '210 EUR', '1\xa0000 Kč', 'Jen nevyřešené (1)', 'Platbu v cizí měně IS v bance nevidí'):
            self.assertContains(page, text)
        self.assertNotContains(page, 'Zadarmo')
        page = self.client.get(self.url, {'unsolved': 1, 'year': unpaid.date.year})
        self.assertContains(page, unpaid.name)
        self.assertNotContains(page, paid.name)

    def test_details_for_the_payment(self):
        race = self.race(1000, 0, vs='01013', account='19-2000145399 / 0800', name='Podzimní & sprint')
        query = parse_qs(urlparse(self.debt(race).qr_url).query)
        self.assertEqual({name: values[0] for name, values in query.items()}, {
            'accountPrefix': '19', 'accountNumber': '2000145399', 'bankCode': '0800', 'amount': '1000.00',
            'currency': 'CZK', 'vs': '01013', 'message': 'TZL Podzimní & sprint', 'size': '200',
        })
        self.assertContains(self.client.get(self.url), 'Údaje pro platbu')

    def test_only_the_rest_is_paid(self):
        for paid, sent, to_pay in ((0, 0, 1000), (0, 400, 600), (700, 0, 300), (700, 400, 300), (1000, 0, 0), (0, 1200, 0)):
            race = self.race(1000, paid)
            if sent:
                EventPayment.objects.create(event=race, bank_transaction=self.bank(-sent), amount=sent)
            self.assertEqual(self.debt(race).to_pay, to_pay, (paid, sent))

    def test_no_qr_code_for_a_strange_account_or_foreign_currency(self):
        for kwargs in (
            {'account': 'SK31 1200 0000 1987 4263 7541'}, {'account': ''}, {'account': '111111/0100 nebo 222222/0800'},
            {'currency': 'EUR'},
        ):
            self.assertIsNone(self.debt(self.race(**kwargs)).qr_url, kwargs)
        self.assertNotIn('vs=', self.debt(self.race(vs='xxxx1013')).qr_url)
        self.assertContains(self.client.get(self.url), 'QR kód nejde vytvořit')

    def test_one_transaction_for_two_races(self):
        races = [self.race(600, vs='', account=''), self.race(400, vs='', account='')]
        bank = self.bank(-1000, vs='5')
        for race, amount, state in ((races[0], 600, 'paid'), (races[1], 500, 'unpaid'), (races[1], 0, 'unpaid'), (races[1], 400, 'paid')):
            url = reverse('events:payment_add', args=[race.pk])
            page = self.client.get(url)
            self.assertContains(page, 'Oddíl')
            self.assertLessEqual(page.context['choices'][0]['suggested'], self.debt(race).missing)
            self.client.post(url, {'bank_transaction': bank.pk, 'amount': amount})
            self.assertEqual(self.debt(race).state, state)

        self.client.post(reverse('events:payment_remove', args=[races[0].payments.get().pk]))
        self.assertEqual(self.debt(races[0]).state, 'unpaid')
        self.client.post(reverse('events:payment_add', args=[races[0].pk]), {'bank_transaction': bank.pk, 'amount': 600})
        self.assertEqual(self.debt(races[0]).sent, 600)

    def test_incoming_payment_cannot_be_assigned(self):
        race, bank = self.race(), self.bank(1000)
        response = self.client.post(reverse('events:payment_add', args=[race.pk]), {'bank_transaction': bank.pk, 'amount': 10})
        self.assertEqual(response.status_code, 404)

    def test_permissions(self):
        self.client.force_login(baker.make(Account, registration_number='TZL9998'))
        race = self.race()
        payment = baker.make(EventPayment, event=race, bank_transaction=self.bank(-5), amount=5)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.get(reverse('events:payment_add', args=[race.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('events:payment_remove', args=[payment.pk])).status_code, 403)
