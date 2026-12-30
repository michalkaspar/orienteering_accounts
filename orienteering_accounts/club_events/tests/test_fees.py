from datetime import date, datetime, timezone
from decimal import Decimal
from unittest import mock

from django.test import SimpleTestCase
from django.urls import reverse
from freezegun import freeze_time

from orienteering_accounts.account.models import Account, Transaction
from orienteering_accounts.club_events.models import ClubEvent
from orienteering_accounts.club_events.questions import find_unclear_price, get_option_price
from orienteering_accounts.club_events.tests.test_club_events import ClubEventsTestCase

AFTER = '2027-05-02 10:00:00'
SHIRT, HOODIE = 'Tričko M – 400 Kč', 'Mikina – 900 Kč'


class OptionPriceTestCase(SimpleTestCase):

    def test_price_at_the_end(self):
        for option, price in ((SHIRT, 400), ('večeře (150 Kč)', 150), ('T3 (4,5 km)', 0), ('100 Kč s sebou', 0), ('Boty 38 – 1500 Kč', 1500)):
            with self.subTest(option=option):
                self.assertEqual(get_option_price(option), price)
                self.assertIsNone(find_unclear_price([option]))

    def test_unclear_price(self):
        for option in ('Boty 38 350 Kč', 'chata 1 500 Kč', 'mapa 99,50 Kč'):
            self.assertEqual(find_unclear_price([option]), option)


@freeze_time('2027-04-12 10:00:00')
class FeesTestCase(ClubEventsTestCase):

    def setUp(self):
        for name in ('send_debts_payment_info_email', 'send_entry_rights_removed_info_email', 'remove_entry_rights_in_oris'):
            patcher = mock.patch.object(Account, name)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.camp = self.make_event({'food': ['večeře – 150 Kč', 'snídaně']}, has_fees=True, price=1000)

    def charge(self, event=None):
        self.client.force_login(self.leader)
        return self.client.post(self.url('charge', event or self.camp))

    def amounts(self, account):
        return [(int(t.amount), t.note) for t in Transaction.objects.filter(account=account)]

    def test_member_sees_the_price_and_nothing_is_charged_before_the_deadline(self):
        self.client.force_login(self.parent)
        self.sign_up(self.camp, self.parent, food=['večeře – 150 Kč'])
        self.assertContains(self.client.get(self.url('detail', self.camp)), '1150 Kč')
        self.charge()
        self.assertEqual(self.amounts(self.parent), [])
        self.camp.refresh_from_db()
        self.assertIsNone(self.camp.charged_at)

    def test_charged_once_and_kept_in_line_with_the_entry(self):
        self.client.force_login(self.parent)
        self.sign_up(self.camp, self.parent, food=['večeře – 150 Kč'])
        self.sign_up(self.camp, self.child)
        with freeze_time(AFTER):
            self.charge()
            self.charge()
            self.assertEqual(self.amounts(self.parent), [(-1150, 'Výjezd do Jizerek: večeře – 150 Kč')])
            self.assertEqual(self.amounts(self.child), [(-1000, 'Výjezd do Jizerek')])
            self.assertEqual(self.parent.balance, self.parent.init_balance - Decimal(1150))

            signup = self.camp.signups.get(account=self.parent)
            self.client.post(self.url('edit_signup', self.camp, signup.pk), {'own_price': '0'})
            self.assertEqual(self.amounts(self.parent), [])
            self.client.post(self.url('edit_signup', self.camp, signup.pk), {'own_price': '700'})
            self.assertEqual(self.amounts(self.parent), [(-700, 'Výjezd do Jizerek')])

            self.client.post(self.url('add_member', self.camp) + f'?account={self.partner.pk}', {})
            self.assertEqual(self.amounts(self.partner), [(-1000, 'Výjezd do Jizerek')])
            self.client.post(self.url('delete_signup', self.camp, signup.pk))
            self.assertEqual(self.amounts(self.parent), [])

    def test_changed_price_of_the_event_corrects_the_accounts(self):
        self.camp.signups.create(account=self.parent)
        with freeze_time(AFTER):
            self.charge()
            data = {
                'own_name': 'Výjezd', 'date_from': '2027-05-08', 'own_place': 'X', 'deadline': '2027-05-01T20:00',
                'leader': self.leader.pk, 'has_fees': 'on', 'price': '800',
            }
            self.client.post(self.url('edit', self.camp), data)
            self.assertEqual(self.amounts(self.parent), [(-800, 'Výjezd')])
            del data['has_fees']
            self.client.post(self.url('edit', self.camp), data)
            self.assertEqual(self.amounts(self.parent), [])

    def test_guest_pays_the_leader(self):
        self.camp.signups.create(guest_name='Host Cizí', guest_birthday=date(1990, 1, 1), guest_gender='M')
        with freeze_time(AFTER):
            self.charge()
            response = self.client.get(self.url('manage', self.camp))
        self.assertContains(response, 'Host Cizí 1000 Kč')
        self.assertFalse(Transaction.objects.exists())

    def test_only_the_leader_charges(self):
        with freeze_time(AFTER):
            self.client.force_login(self.parent)
            self.assertEqual(self.client.post(self.url('charge', self.camp)).status_code, 403)

    def test_member_cannot_set_an_own_price(self):
        self.client.force_login(self.parent)
        self.sign_up(self.camp, self.parent, own_price='0')
        self.assertEqual(self.camp.signups.get().price, 1000)

    def test_order_of_clothes(self):
        self.client.force_login(self.leader)
        self.client.post(reverse('club_events:create'), {
            'kind': 'sale', 'own_name': 'Klubové oblečení', 'deadline': '2027-05-01T20:00', 'leader': self.leader.pk,
            'has_fees': 'on', 'ask_goods': 'on', 'options_goods': f'{SHIRT}, {HOODIE}',
        })
        sale = ClubEvent.objects.get(kind='sale')
        self.assertEqual(sale.date_from, date(2027, 5, 1))

        self.client.force_login(self.parent)
        self.assertContains(self.sign_up(sale, self.parent), 'aspoň u jedné věci')
        self.sign_up(sale, self.parent, goods_0='2', goods_1='1')
        signup = sale.signups.get()
        self.assertEqual((signup.price, signup.summary), (1700, f'2× {SHIRT}, {HOODIE}'))
        self.assertEqual(ClubEvent.objects.get(pk=sale.pk).get_totals()[0]['options'], [(SHIRT, 2), (HOODIE, 1)])
        self.assertContains(self.client.get(self.url('detail', sale), {'form': self.parent.pk}), 'value="2"')

    def test_price_must_be_clear(self):
        self.client.force_login(self.leader)
        data = {
            'kind': 'sale', 'own_name': 'Boty', 'deadline': '2027-05-01T20:00', 'leader': self.leader.pk, 'has_fees': 'on',
            'ask_goods': 'on',
        }
        response = self.client.post(reverse('club_events:create'), {**data, 'options_goods': 'Boty 38 350 Kč'})
        self.assertContains(response, 'není jasná')
        response = self.client.post(reverse('club_events:create'), {**data, 'options_goods': 'Boty'})
        self.assertContains(response, 'Napiš vložné')

    def test_events_are_among_the_races_in_the_account(self):
        free = self.make_event(own_name='Mapáč')
        for event in (self.camp, free):
            event.signups.create(account=self.parent, created_by=self.parent)
        url = reverse('accounts:transactions', args=[self.parent.key])
        response = self.client.get(url)
        self.assertContains(response, 'Mapáč</a>', count=1)
        self.assertContains(response, 'zatím nestrženo', count=1)
        with freeze_time(AFTER):
            self.charge()
            response = self.client.get(url)
        self.assertContains(response, 'Výjezd do Jizerek</a>', count=1)
        self.assertNotContains(response, 'zatím nestrženo')

    def test_next_year_event_stays_among_the_current_ones(self):
        event = self.make_event(own_name='Lednový kemp', date_from=date(2028, 1, 10), date_to=None,
                                deadline=datetime(2028, 1, 5, tzinfo=timezone.utc))
        event.signups.create(account=self.parent)
        with freeze_time('2028-01-02'):
            html = self.client.get(reverse('accounts:transactions', args=[self.parent.key])).content.decode()
        self.assertLess(html.index('Lednový kemp'), html.index('id="pane-others"'))
