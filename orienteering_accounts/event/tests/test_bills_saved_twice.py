from django.urls import reverse

from orienteering_accounts.entry.models import EntryCost
from orienteering_accounts.event.models import SharedCost
from orienteering_accounts.event.tests.test_settlement import SettlementTestCase


class BillsSavedTwiceTestCase(SettlementTestCase):

    def setUp(self):
        super().setUp()
        self.entry = self.make_entry()
        self.url = reverse('events:bills', args=[self.event.pk, self.leader.leader_key])

    def post(self, version, total=400):
        return self.client.post(self.url, {
            'version': version, 'kind_override': 'B', 'costs-TOTAL_FORMS': 1, 'costs-INITIAL_FORMS': 0,
            'costs-0-kind': 'TRANSPORT', 'costs-0-name': 'Autobus', 'costs-0-total': total,
            'costs-0-contribution': 'NONE', 'costs-0-nights': 1, 'costs-0-entries': [self.entry.pk],
        })

    def test_page_from_before_the_last_saving_does_not_add_the_costs_again(self):
        version = self.client.get(self.url, {'without_results': 1}).context['version']
        self.post(version)
        balance = self.entry.account.balance
        response = self.post(version)
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.assertEqual(SharedCost.objects.count(), 1)
        self.assertEqual(EntryCost.objects.count(), 2)
        self.assertEqual(self.entry.account.balance, balance)

    def test_too_high_cost_is_refused(self):
        self.assertEqual(self.post('0', total=2_000_000_000).status_code, 200)
        self.assertFalse(SharedCost.objects.exists())
