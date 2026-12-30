import uuid
from unittest import mock

from django.template.loader import render_to_string
from django.test import TestCase, override_settings
from django.urls import reverse
from model_bakery import baker


@override_settings(PROJECT_DOMAIN='is.example')
class MailLinksUseHttpsTestCase(TestCase):

    def setUp(self):
        self.leader = baker.make('account.Account', email='leader@example.com', leader_key=uuid.uuid4())
        self.event = baker.make('event.Event', leader=self.leader)

    def _sent_html(self, send):
        with mock.patch('orienteering_accounts.core.utils.emails.send_email') as send_email:
            send()
        return send_email.call_args.kwargs['html_content']

    def test_leader_assigned_email_links_over_https(self):
        html = self._sent_html(self.event.send_leader_assigned_email)

        path = reverse('events:entries_preview', args=[self.event.pk, self.leader.leader_key])
        self.assertIn(f'https://is.example{path}', html)
        self.assertNotIn('http://is.example', html)

    def test_account_emails_link_to_transactions_over_https(self):
        for template in [
            'emails/account_debts_payment_info.html',
            'emails/account_entry_rights_restored_info.html',
            'emails/account_entry_rights_removed_info.html',
        ]:
            with self.subTest(template=template):
                html = render_to_string(template, {'account': self.leader, 'domain': 'is.example'})

                path = reverse('accounts:transactions', args=[self.leader.key])
                self.assertIn(f'https://is.example{path}', html)
                self.assertNotIn('http://is.example', html)
