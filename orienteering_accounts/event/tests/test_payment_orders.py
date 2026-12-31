from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import requests
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from model_bakery import baker

from orienteering_accounts.account.models import Account
from orienteering_accounts.entry.models import Entry
from orienteering_accounts.event.models import Event, EventPaymentOrder
from orienteering_accounts.event.payment_orders import get_treasurer_url, send_late_reviews, send_review_reminders
from orienteering_accounts.event.tests.test_payments import PaymentsTestCase

BALANCE = 'orienteering_accounts.oris.client.ORISClient.get_club_event_balance'


def balance(total, paid=0):
    return SimpleNamespace(total=total, paid=paid, to_be_paid=total - paid, currency='CZK', payment_vs='1013')


@override_settings(EVENT_PAYMENT_EMAILS_SEND_TO=['spravce@example.com'], EVENT_PAYMENT_TREASURER_EMAILS=['pokladna@example.com'])
class PaymentOrderTestCase(PaymentsTestCase):

    def setUp(self):
        super().setUp()
        patcher = mock.patch(BALANCE, return_value=balance(1000))
        self.oris = patcher.start()
        self.addCleanup(patcher.stop)
        self.admin = baker.make(Account, registration_number='TZL9999', first_name='Petr', email='petr@example.com', is_superuser=True)
        self.client.force_login(self.admin)
        self.leader = baker.make(Account, registration_number='TZL0001', last_name='A', email='vedouci@example.com')
        self.member = baker.make(Account, registration_number='TZL0002', last_name='B', email='clen@example.com', email2='rodic@example.com')
        self.event = self.race(days=5, leader=self.leader, processing_state='UNPROCESSED', balance_synced_at=None)
        baker.make(Entry, event=self.event, account=self.member, services_only=False)
        self.url = reverse('events:payment_order', args=[self.event.pk])
        mail.outbox.clear()

    def post(self, kind, **data):
        page = self.client.get(self.url)
        people = {'leaders': [self.leader.pk], 'entered': [self.member.pk]}
        return self.client.post(self.url, {'kind': kind, 'note': 'Vzkaz', 'seen': page.context['seen'], **people, **data})

    def age(self, days):
        Event.objects.update(payment_review_sent_at=timezone.now() - timedelta(days=days))


class ReviewTestCase(PaymentOrderTestCase):

    def test_administrator_gets_a_link_to_the_page(self):
        Event.send_payment_info_emails()
        message, = mail.outbox
        self.assertEqual(message.to, ['spravce@example.com'])
        self.assertIn(self.url, message.alternatives[0][0])
        self.assertNotIn('None', message.alternatives[0][0])

    @override_settings(EVENT_PAYMENT_TREASURER_EMAILS=[])
    def test_without_treasurer_it_works_as_before(self):
        Event.send_payment_info_emails()
        self.age(3)
        send_review_reminders()
        message, = mail.outbox
        self.assertNotIn(self.url, message.alternatives[0][0])

    def test_nothing_to_pay_is_not_sent_until_somebody_enters(self):
        self.oris.return_value = balance(0)
        Event.send_payment_info_emails()
        send_late_reviews()
        self.event.refresh_from_db()
        self.assertEqual((mail.outbox, self.event.processing_state), ([], 'PAYMENT_INFO_EMAIL_SENT'))

        Event.objects.update(balance_total=300, processing_state='LEADER_EMAIL_SENT')
        self.oris.return_value = balance(300)
        send_late_reviews()
        send_late_reviews()
        self.event.refresh_from_db()
        self.assertEqual((len(mail.outbox), self.event.processing_state), (1, 'LEADER_EMAIL_SENT'))

    def test_races_billed_together_have_one_email_until_it_is_solved(self):
        Event.send_payment_info_emails()
        second, third = (
            self.race(days=6, processing_state='UNPROCESSED', oris_multi_parent_id=self.event.oris_id) for _ in range(2)
        )
        Event.objects.filter(pk=third.pk).update(processing_state='BILLS_SOLVED')
        Event.send_payment_info_emails()
        self.assertEqual(len(mail.outbox), 1)
        self.post('TREASURER')
        Event.objects.filter(pk=third.pk).update(processing_state='UNPROCESSED')
        Event.send_payment_info_emails()
        self.assertEqual([message.to[0] for message in mail.outbox], ['spravce@example.com', 'pokladna@example.com', 'spravce@example.com'])

    def test_reminder_every_two_days_until_it_is_sent(self):
        Event.send_payment_info_emails()
        send_review_reminders()
        self.assertEqual(len(mail.outbox), 1)
        self.age(3)
        send_review_reminders()
        send_review_reminders()
        self.assertEqual(len(mail.outbox), 2)
        self.assertIn('připomínka', mail.outbox[1].subject)
        Event.objects.update(payment_review_reminded_at=timezone.now() - timedelta(days=3))
        send_review_reminders()
        self.assertEqual(len(mail.outbox), 3)
        self.post('SKIPPED')
        Event.objects.update(payment_review_reminded_at=None)
        send_review_reminders()
        self.assertEqual(len(mail.outbox), 3)

    def test_paid_race_is_not_reminded(self):
        Event.send_payment_info_emails()
        self.age(3)
        Event.objects.update(balance_paid=1000)
        send_review_reminders()
        self.assertEqual(len(mail.outbox), 1)


class OrderTestCase(PaymentOrderTestCase):

    def test_recipients(self):
        for kind, copies in (
            ('TREASURER', []), ('LEADER', ['vedouci@example.com']), ('ENTERED', ['clen@example.com', 'rodic@example.com']),
        ):
            mail.outbox.clear()
            self.assertRedirects(self.post(kind), reverse('events:payments'))
            message, = mail.outbox
            self.assertEqual((message.to, message.cc, message.reply_to), (['pokladna@example.com'], copies, ['petr@example.com']))
            self.assertIn('Vzkaz', message.body)
        self.assertEqual(EventPaymentOrder.objects.count(), 3)
        self.assertContains(self.client.get(reverse('events:payments')), 'kopie: clen@example.com, rodic@example.com')

    def test_preselected_recipients(self):
        for leader, level, kind in (
            (self.leader, 1, 'LEADER'), (self.leader, 4, 'LEADER'), (self.admin, 1, 'TREASURER'), (self.admin, 8, 'TREASURER'),
            (self.admin, 4, 'ENTERED'), (self.admin, 16, 'ENTERED'), (None, 2, 'TREASURER'), (None, 13, 'ENTERED'),
        ):
            Event.objects.update(leader=leader, level={'oris_id': level})
            self.assertEqual(self.client.get(self.url).context['kind'], kind, (leader, level))
        # Another administrator has opened a race led by the one who checks the payments
        checker = baker.make(Account, registration_number='TZL0003', email='Spravce@example.com')
        Event.objects.update(leader=checker, level={'oris_id': 1})
        self.assertEqual(self.client.get(self.url).context['kind'], 'TREASURER')

    def test_email_has_everything_about_the_race(self):
        Event.objects.update(venue='Ukázkov, náměstí', region='HA')
        self.post('TREASURER')
        html = mail.outbox[0].alternatives[0][0]
        for text in ('Ukázkov, náměstí', 'HA', 'Zavod?id=', 'PrehledVkladu?id=', 'PrehledPrihlasenych?id=',
                     reverse('events:entries', args=[self.event.pk])):
            self.assertIn(text, html)

    def test_unchecked_and_foreign_people_get_nothing(self):
        self.post('ENTERED', entered=[])
        self.assertEqual(mail.outbox[0].cc, [])
        self.post('ENTERED', entered=[self.leader.pk])
        self.assertEqual(len(mail.outbox), 1)

    def test_changed_amount_has_to_be_checked_again(self):
        page = self.client.get(self.url)
        Event.objects.update(balance_total=1200)
        response = self.client.post(self.url, {'kind': 'TREASURER', 'seen': page.context['seen'], 'note': 'Můj vzkaz'})
        self.assertContains(response, 'částka změnila')
        self.assertContains(response, 'Můj vzkaz')
        self.assertEqual(mail.outbox, [])

    def test_double_click_sends_one_email(self):
        page = self.client.get(self.url)
        for _ in range(2):
            response = self.client.post(self.url, {'kind': 'TREASURER', 'seen': page.context['seen']})
        self.assertContains(response, 'už je vyřízená')
        self.assertEqual(len(mail.outbox), 1)

    def test_failed_email_is_not_recorded(self):
        with mock.patch('orienteering_accounts.event.payment_orders.email_utils.send_email', side_effect=OSError), \
                self.assertLogs(level='ERROR'):
            self.assertContains(self.post('TREASURER'), 'nepodařilo odeslat')
        self.assertFalse(EventPaymentOrder.objects.exists())

    def test_oris_outage_shows_the_last_amount(self):
        Event.objects.update(balance_synced_at=timezone.now() - timedelta(hours=5))
        for failure in ({'side_effect': requests.ConnectionError}, {'return_value': None}):
            self.oris.configure_mock(**{'side_effect': None, **failure})
            page = self.client.get(self.url)
            self.assertContains(page, 'ORIS teď neodpovídá')
            self.assertEqual(page.context['to_pay'], 1000)

    def test_permissions(self):
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, {'kind': 'SKIPPED', 'seen': 'x'}).status_code, 403)
        self.assertFalse(EventPaymentOrder.objects.exists())


class DetailsTestCase(PaymentOrderTestCase):

    def test_treasurer_sees_the_current_amount_without_login(self):
        self.post('TREASURER')
        url = get_treasurer_url(self.event)
        self.assertIn(url, mail.outbox[0].alternatives[0][0])
        path = url.split('/', 3)[3]
        self.client.logout()
        Event.objects.update(balance_synced_at=timezone.now() - timedelta(days=3))
        self.oris.return_value = balance(1450)
        page = self.client.get(f'/{path}')
        self.assertEqual(page.context['debt'].to_pay, 1450)
        self.assertContains(page, 'amount=1450.00')

        calls = self.oris.call_count
        self.client.get(f'/{path}')
        self.assertEqual(self.oris.call_count, calls)  # a refresh of the page does not load ORIS

        Event.objects.update(balance_paid=1450)
        self.assertContains(self.client.get(f'/{path}'), 'Teď není co platit')
        Event.objects.update(cancelled=True)
        self.assertContains(self.client.get(f'/{path}'), 'nic neplať')

    def test_made_up_link(self):
        self.assertEqual(self.client.get(reverse('events:payment_details', args=[f'{self.event.pk}:x'])).status_code, 404)
