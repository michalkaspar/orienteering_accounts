from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import requests
from django.core import mail
from django.test import SimpleTestCase

from orienteering_accounts.entry.models import EntryCost
from orienteering_accounts.event.models import Event, SharedCost
from orienteering_accounts.event.tests.test_settlement import BasePageTestCase
from orienteering_accounts.oris.exchange_rates import get_exchange_rate_to_czk

RATE = 'orienteering_accounts.event.models.get_exchange_rate_to_czk'


class ForeignCurrencyTestCase(BasePageTestCase):
    HOTEL = {'kind': 'ACCOMMODATION', 'name': 'Hotel', 'total': '100.50', 'is_in_event_currency': 'True'}

    def setUp(self):
        super().setUp()
        self.event.currency, self.event.exchange_rate = 'EUR', Decimal('24.3')
        self.event.save()
        patcher = mock.patch(RATE, side_effect=requests.ConnectionError)
        self.download = patcher.start()
        self.addCleanup(patcher.stop)

    def forget_rate(self):
        Event.objects.update(exchange_rate=1)

    def data(self, *costs, exchange_rate='24.3', **kwargs):
        return super().data(*costs, exchange_rate=exchange_rate, **kwargs)

    def preview(self, *costs, **kwargs):
        return self.client.post(self.url + '?preview=1', self.data(*costs, **kwargs)).json()

    def test_page_says_the_currency_and_the_rate(self):
        page = self.client.get(self.url)
        self.assertContains(page, 'Tenhle závod je v EUR, ne v korunách')
        self.assertContains(page, 'value="24.3"')
        self.assertContains(page, '100 EUR = 2')
        self.assertFalse(self.download.called)

    def test_czech_race_does_not_mention_currencies(self):
        Event.objects.update(currency='CZK', exchange_rate=1)
        page = self.client.get(self.url)
        for text in ('currency', 'is_in_event_currency', 'exchange_rate', 'Kurz'):
            self.assertNotContains(page, text)
        # A cost in a currency that the race does not have stays in crowns
        self.client.post(self.url, self.data({**self.HOTEL, 'total': '100'}))
        self.assertEqual(SharedCost.objects.get().total_czk, 100)

    def test_costs_in_both_currencies(self):
        costs = self.preview(self.HOTEL, self.BUS)['costs']
        self.assertEqual((costs['costs-0']['total'], costs['costs-0']['from'], costs['costs-0']['to']), (2442, 1221, 1221))
        self.assertNotIn('total', costs['costs-1'])
        self.assertEqual(costs['costs-1']['from'], 250)

        self.client.post(self.url, self.data(self.HOTEL, self.BUS))
        self.assertEqual(sum(c.price for c in EntryCost.objects.filter(shared_cost__name='Hotel')), 2442)
        page = self.client.get(self.url)
        self.assertContains(page, 'value="100.5"')
        self.assertContains(page, 'value="500"')

    def test_strange_totals(self):
        for cost in ({**self.BUS, 'total': '10.5'}, {**self.HOTEL, 'total': '9999999'}, {**self.HOTEL, 'total': '-1'}):
            with self.subTest(cost=cost):
                self.assertContains(self.client.post(self.url, self.data(cost)), 'Něco chybí ve společných nákladech')
                self.assertEqual(self.preview(cost)['costs'], {})

    def test_leader_changes_the_rate(self):
        self.assertIn('2\xa0500 Kč', self.preview(exchange_rate='25')['people'])
        self.event.refresh_from_db()
        self.assertEqual(self.event.exchange_rate, Decimal('24.3'))

        self.client.post(self.url, self.data(exchange_rate='25'))
        self.event.refresh_from_db()
        self.assertEqual((self.event.exchange_rate, self.event.is_exchange_rate_manual), (25, True))
        self.assertEqual(self.amounts(self.adult)['ENTRY', ''], -1250)

        self.event._update_exchange_rate()
        self.assertFalse(self.download.called)

    def test_unchanged_rate_is_not_manual(self):
        self.client.post(self.url, self.data())
        self.event.refresh_from_db()
        self.assertFalse(self.event.is_exchange_rate_manual)

    def test_bills_cannot_be_saved_without_the_rate(self):
        self.forget_rate()
        page = self.client.get(self.url)
        self.assertContains(page, 'Částky uvidíš, až nahoře doplníš kurz.')
        self.assertNotContains(page, 'Zaplatí člen')
        for rate in ('', '1', '0', '-5', 'x'):
            for extra in ({}, {'draft': '1'}):
                with self.subTest(rate=rate, extra=extra):
                    self.assertEqual(self.client.post(self.url, self.data(exchange_rate=rate, **extra)).status_code, 200)
        self.event.refresh_from_db()
        self.assertFalse(self.event.bills_solved or EntryCost.objects.exists())

        self.client.post(self.url, self.data(exchange_rate='24'))
        self.assertEqual(self.amounts(self.adult)['ENTRY', ''], -1200)

    def test_missing_rate_is_downloaded_when_the_page_opens(self):
        self.forget_rate()
        self.download.side_effect = None
        self.download.return_value = Decimal('24.5')
        self.assertContains(self.client.get(self.url), 'value="24.5"')

    def test_nothing_written_is_lost_while_the_rate_is_missing(self):
        self.forget_rate()
        name = f'club__{self.adult.pk}__fee'
        people = self.preview(exchange_rate='', **{name: '70', f'note__{self.adult.pk}': 'Díky'})['people']
        self.assertInHTML(f'<input type="hidden" name="{name}" value="70">', people)
        self.assertInHTML(f'<input type="hidden" name="note__{self.adult.pk}" value="Díky">', people)

    def test_difference_from_oris_is_in_both_currencies(self):
        self.get_club_event_balance.return_value = SimpleNamespace(to_be_paid=Decimal(600), currency='EUR')
        self.assertContains(self.client.get(self.url), 'V korunách je to 13\xa0365 Kč a 14\xa0580 Kč.')

    def test_email_to_the_leader(self):
        self.leader.email = 'leader@example.com'
        self.leader.save()
        for currency, is_mentioned in (('EUR', True), ('CZK', False)):
            mail.outbox.clear()
            Event.objects.update(currency=currency, processing_state=Event.ProcessingType.LEADER_EMAIL_SENT)
            Event.objects.get(pk=self.event.pk).send_leader_debts_email()
            self.assertEqual('ne v korunách' in mail.outbox[0].alternatives[0][0], is_mentioned)


class ExchangeRateTestCase(SimpleTestCase):

    def test_rate_has_reasonable_digits(self):
        for downloaded, expected in (('24.3118764', '24.312'), ('0.06234567', '0.062346')):
            response = mock.Mock(**{'json.return_value': {'data': {'rates': {'CZK': downloaded}}}})
            with mock.patch('orienteering_accounts.oris.exchange_rates.requests.get', return_value=response):
                self.assertEqual(get_exchange_rate_to_czk('EUR'), Decimal(expected))
