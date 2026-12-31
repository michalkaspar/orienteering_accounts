import re
import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from bs4 import BeautifulSoup
from django.core import mail
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase, override_settings
from model_bakery import baker

from orienteering_accounts.account.google_group_check import CheckedAddress, GoogleGroupCheck
from orienteering_accounts.account.models import Account, MembershipSeason
from orienteering_accounts.core.utils.emails import _prepare_plaintext
from orienteering_accounts.event.models import Event


@override_settings(
    PROJECT_DOMAIN='is.example', CLUB_BANK_ACCOUNT_NUMBER='1000000005', CLUB_BANK_CODE='0800',
    ACCOUNT_CREATED_EMAILS_SEND_TO=['admin@example.com'], EVENT_PAYMENT_EMAILS_SEND_TO=['admin@example.com'],
)
class EmailsTestCase(TestCase):
    """Every e-mail the IS sends, with the real data around it."""

    def setUp(self):
        self.account = baker.make(
            Account, first_name='Jana', last_name='Ukázková', registration_number='TZL8501', born_year=85,
            email='jana@example.com', email2='', init_balance=0, key=uuid.uuid4(), leader_key=uuid.uuid4(),
        )
        self.account.transactions.create(amount=Decimal('-1250'), purpose='ENTRY', author_name='x')
        self.event = baker.make(
            Event, name='Český pohár & přátelé', date=date(2027, 5, 8), leader=self.account, oris_id=1234, venue='Vsetín',
            organizer_1={'name': 'KOB'}, entry_bank_account='123/0100', region='Morava',
        )

    def get_emails(self):
        season = MembershipSeason.for_year(2027)
        checked = SimpleNamespace(account=self.account, member=SimpleNamespace(
            first_name='Jana', last_name='Ukázková', registration_number='TZL8501', member_from=date(2020, 1, 1), member_to=None,
        ))
        leader = {'event': self.event, 'bills_url': 'https://is.example/b/', 'entries_url': 'https://is.example/e/'}
        rendered = {
            'event_payment_info': {
                'event': self.event, 'club_id': '1',
                'event_balance': SimpleNamespace(to_be_paid=Decimal(1200), currency='CZK', payment_vs='77'),
            },
            'event_leader_assigned': leader, 'event_entries': leader, 'event_debts': leader,
            'membership_season_created': {'season': season},
            'membership_check': {'check': {'unregistered': [checked], 'unpaid': [], 'archived': []}, 'domain': 'is.example'},
            'removed_entry_rights': {'accounts': [self.account]},
            'removed_from_googlespace': {'accounts': [self.account]},
            'google_group_check': {'check': GoogleGroupCheck(
                missing=[CheckedAddress('jana@example.com', [self.account])], extra=[CheckedAddress('nikdo@example.com', [])],
            )},
        }
        emails = {name: render_to_string(f'emails/{name}.html', context) for name, context in rendered.items()}

        account = Account.objects.get(pk=self.account.pk)
        for name, send in {
            'account_payment_info': lambda: account.send_payment_info_email(season),
            'account_rest_payment_info': account.send_rest_payment_info_email,
            'account_debts_payment_info': account.send_debts_payment_info_email,
            'account_entry_rights_removed_info': account.send_entry_rights_removed_info_email,
            'account_entry_rights_restored_info': account.send_entry_rights_restored_info_email,
            'account_created_info': account.send_account_created_info_email,
            'unregistered_membership_payment': account.send_unregistered_membership_payment_email,
            'partial_membership_payment': lambda: account.send_partial_membership_payment_email(Decimal(1000), 2027),
            'password_link': lambda: account.send_password_link_email('https://is.example/password/a/b/'),
        }.items():
            mail.outbox.clear()
            send()
            emails[name] = mail.outbox[0].alternatives[0][0]
        return emails

    def test_every_email_has_the_club_look_and_working_links(self):
        for name, html in self.get_emails().items():
            with self.subTest(email=name):
                soup = BeautifulSoup(html, 'html.parser')
                self.assertEqual(soup.img['src'], 'https://is.example/static/logo.png')
                self.assertEqual(len(soup.find_all('h1')), 1)
                for link in soup.find_all('a'):
                    self.assertRegex(link['href'], r'^(https://[^/]+/|mailto:)')
                    self.assertTrue(link.get_text().strip())
                self.assertNotIn('{', re.sub(r'<style>.*</style>', '', html, flags=re.S))

    def test_payment_details(self):
        emails = self.get_emails()
        for name in ('account_debts_payment_info', 'account_entry_rights_removed_info'):
            with self.subTest(email=name):
                text = _prepare_plaintext(emails[name])
                for line in ('Číslo účtu: 1000000005/0800', 'Variabilní symbol: 10008501', 'Zpráva: OP Mistrovské soutěže Jana Ukázková'):
                    self.assertIn(line, text.split('\n'))
                self.assertIn('Na vyrovnání stačí 1 250 Kč', text)
                self.assertIn('vs=10008501', emails[name])


class PlainTextTestCase(SimpleTestCase):

    def test_text_is_readable(self):
        html = '''<html><head><title>T</title><style>p { color: red }</style></head><body><!-- note -->
            <h1>Nadpis</h1><p>Ahoj,<br>text   s
            <a href="https://a.cz/x">odkazem</a> a <a href="mailto:a@b.cz">a@b.cz</a></p>
            <table><tr><td>Částka: </td><td>500&nbsp;Kč</td></tr><tr><td>VS: </td><td>1</td></tr></table>
            <ul><li>první</li><li>druhá</li></ul><a href="https://a.cz/y">https://a.cz/y</a></body></html>'''
        self.assertEqual(
            _prepare_plaintext(html),
            'Nadpis\n\nAhoj,\ntext s odkazem: https://a.cz/x a a@b.cz\n\nČástka: 500 Kč\nVS: 1\n\n- první\n- druhá\n\nhttps://a.cz/y',
        )
