import uuid
from datetime import datetime, timezone

from django.test import TestCase
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.account.models import Account


class EntriesListTestCase(TestCase):

    def test_both_emails_and_time_of_the_entry(self):
        leader = baker.make(Account, registration_number='TZL7001', leader_key=uuid.uuid4(), is_active=True)
        event = baker.make('event.Event', leader=leader)
        for number, email, email2 in (
            ('TZL1501', 'mama@example.cz', 'tata@example.cz'),
            ('TZL1701', 'Mama@example.cz', ''),
            ('TZL1801', None, ''),
        ):
            baker.make(
                'entry.Entry', event=event, category_name='H12', oris_created=datetime(2026, 12, 30, 17, 5, tzinfo=timezone.utc),
                account=baker.make(Account, registration_number=number, email=email, email2=email2, is_active=True),
            )
        response = self.client.get(reverse('events:entries_preview', args=[event.pk, leader.leader_key]))
        self.assertEqual(response.context['email_recipients'].lower(), 'mama@example.cz, tata@example.cz')
        self.assertContains(response, 'mama@example.cz<br>tata@example.cz')
        self.assertContains(response, '30.12.2026 18:05', 3)

    def test_sorted_by_surname(self):
        leader = baker.make(Account, registration_number='TZL7001', leader_key=uuid.uuid4(), is_active=True)
        event = baker.make('event.Event', leader=leader)
        for number, (last_name, first_name) in enumerate((('Novák', 'Petr'), ('Adam', 'Karel'), ('Novák', 'Jan'))):
            baker.make('entry.Entry', event=event, account=baker.make(
                Account, registration_number=f'TZL150{number}', last_name=last_name, first_name=first_name, is_active=True))
        self.assertEqual([str(entry.account) for entry in event.racing_entries], ['Adam Karel', 'Novák Jan', 'Novák Petr'])
