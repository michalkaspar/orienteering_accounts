from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone
from model_bakery import baker

from orienteering_accounts.account.models import Account, Transaction
from orienteering_accounts.entry.models import Entry
from orienteering_accounts.event.models import Event
from orienteering_accounts.event.tests.test_settlement import SettlementTestCase
from orienteering_accounts.oris.models import Result


class RunnersFromResultsMixin:
    """People in the results without an entry in ORIS."""

    def setUp(self):
        super().setUp()
        self.event.date = timezone.localdate() - timedelta(days=1)
        self.event.level = {'oris_id': 3}  # a common race, active adults pay a half
        self.event.save()
        self.entered = self.make_entry('H40', 75)
        self.runner = baker.make(
            Account, registration_number='TZL7599', first_name='Petr', last_name='Bez', born_year=75, email2='',
            init_balance=0, is_active=True,
        )
        self.set_results(self.entered.account.registration_number, 'TZL7599')
        self.url = reverse('events:bills', args=[self.event.pk, self.leader.leader_key])

    def set_results(self, *numbers, time='30:00'):
        cache.clear()
        self.get_event_results.return_value = {
            number: Result(ClassDesc='H40', RegNo=number, Time=time) for number in numbers
        }


class RunnersFromResultsTestCase(RunnersFromResultsMixin, SettlementTestCase):

    def post(self, **data):
        return self.client.post(self.url, {
            'kind_override': 'B', 'costs-TOTAL_FORMS': 0, 'costs-INITIAL_FORMS': 0, **data
        })

    def test_bills_offer_the_runner(self):
        response = self.client.get(self.url)
        entry = Entry.objects.get(account=self.runner)
        self.assertTrue(entry.from_results)
        self.assertEqual((entry.fee, entry.category_name), (100, 'H40'))
        self.assertContains(response, 'Ve výsledcích jsou, ale přihlášku v ORISu nemají')
        self.assertContains(response, f'name="fee__{entry.pk}"')
        self.assertNotContains(response, f'name="fee__{self.entered.pk}"')
        # Nothing is charged before the leader closes the bills
        self.assertFalse(Transaction.objects.filter(account=self.runner).exists())

    def test_opening_again_does_not_duplicate(self):
        self.client.get(self.url)
        self.client.get(self.url)
        self.assertEqual(self.event.entries.count(), 2)

    def test_closing_charges_the_fee_of_the_leader(self):
        self.client.get(self.url)
        entry = Entry.objects.get(account=self.runner)
        # 80 is under the fee of the category, so an active adult pays a half
        self.post(**{f'fee__{entry.pk}': '80', f'fee__{self.entered.pk}': '1'})
        charge = Transaction.objects.get(account=self.runner)
        self.assertEqual((charge.amount, charge.note), (Decimal(-40), 'Start bez přihlášky v ORISu.'))
        entry.refresh_from_db()
        self.assertEqual(entry.fee, 80)
        # The fee of the others is the one from ORIS
        self.entered.refresh_from_db()
        self.assertEqual(self.entered.fee, 100)

    def test_paid_on_the_spot(self):
        self.client.get(self.url)
        entry = Entry.objects.get(account=self.runner)
        self.post(**{f'fee__{entry.pk}': '0'})
        self.assertEqual(Transaction.objects.get(account=self.runner).amount, 0)

    def test_did_not_start(self):
        self.set_results('TZL7599', time='DNS')
        self.client.get(self.url)
        self.assertFalse(Entry.objects.filter(account=self.runner).exists())

    def test_removed_when_the_results_are_corrected(self):
        self.client.get(self.url)
        self.set_results(self.entered.account.registration_number)
        self.client.get(self.url)
        self.assertEqual(list(self.event.entries.all()), [self.entered])

    def test_services_without_entry_are_kept(self):
        services = [{'Service': {'ID': 5, 'NameCZ': 'Oběd'}, 'TotalFee': '120'}]
        baker.make(Entry, event=self.event, account=self.runner, services_only=True, fee=0, additional_services=services)
        self.client.get(self.url)
        entry = Entry.objects.get(account=self.runner)
        self.assertEqual((entry.services_only, entry.fee, entry.additional_services), (False, 100, services))
        self.set_results(self.entered.account.registration_number)
        self.client.get(self.url)
        entry.refresh_from_db()
        self.assertEqual((entry.services_only, entry.from_results, entry.fee), (True, False, 0))

    def test_not_on_the_day_of_the_race(self):
        # The import of entries still runs that day and would remove them
        self.event.date = timezone.localdate()
        self.event.save()
        self.client.get(self.url)
        self.assertFalse(Entry.objects.filter(account=self.runner).exists())

    def test_relays_are_left_out(self):
        self.event.discipline = {'oris_id': list(settings.ORIS_RELAY_RACE_IDS)[0]}
        self.event.save()
        self.client.get(self.url)
        self.assertFalse(Entry.objects.filter(account=self.runner).exists())


class BillsEmailTestCase(RunnersFromResultsMixin, SettlementTestCase):
    """The leader is written to once the results are known, with the runners without an entry already found."""

    def setUp(self):
        super().setUp()
        self.leader.email = 'vedouci@example.cz'
        self.leader.save()
        self.event.processing_state = self.event.ProcessingType.LEADER_EMAIL_SENT
        self.event.handled = True
        self.event.save()

    def _run(self):
        mail.outbox.clear()
        Event.send_leader_debts_emails()
        return mail.outbox[0].body if mail.outbox else None

    def test_email_names_the_runners(self):
        body = self._run()
        self.assertIn('Petr Bez, H40', body)
        self.assertNotIn('až budou v ORISu výsledky', body)
        self.assertTrue(Entry.objects.get(account=self.runner).from_results)
        self.assertIsNone(self._run())

    def test_email_is_sent_without_results_and_the_bills_look_again(self):
        self.get_event_results.return_value = {}
        body = self._run()
        self.assertIn('až budou v ORISu výsledky', body)
        self.assertNotIn('Petr Bez', body)
        self.assertEqual(self.get_event_results.call_count, 1)
        self.assertTemplateUsed(self.client.get(self.url), 'event/event_bills_no_results.html')
        warning = 'V ORISu nejsou výsledky našich závodníků'
        self.assertContains(self.client.get(self.url + '?without_results=1'), warning)
        self.set_results('TZL7599')
        response = self.client.get(self.url)
        self.assertContains(response, 'Petr Bez')
        self.assertNotContains(response, warning)

    def test_training_does_not_mention_results(self):
        self.get_event_results.return_value = {}
        self.event.level = {'oris_id': list(settings.ORIS_TRAINING_LEVEL_IDS)[0]}
        self.event.save()
        self.assertNotIn('výsledky', self._run())
        self.assertNotContains(self.client.get(self.url), 'V ORISu nejsou výsledky')
