from decimal import Decimal

from django.test import TestCase
from model_bakery import baker

from orienteering_accounts.account.models import Account

STAGE, MULTI_STAGE = 5, 16


class StagesInAccountTestCase(TestCase):

    def setUp(self):
        self.account = baker.make(Account, init_balance=0, registration_number='TZL8001')

    def add(self, level, amount, is_future=True, purpose='ENTRY', entry=None):
        entry = entry or baker.make('entry.Entry', account=self.account, event=baker.make('event.Event', level={'oris_id': level}))
        return entry.transactions.create(
            account=self.account, amount=Decimal(amount), purpose=purpose, is_future=is_future, author_name='System'
        )

    def test_only_free_stages_waiting_for_bills_are_hidden(self):
        self.add(STAGE, 0)
        shirt = self.add(STAGE, 0)
        self.add(STAGE, -100, purpose='ENTRY_OTHER', entry=shirt.origin_entry)
        shown = {self.add(MULTI_STAGE, 0), self.add(STAGE, -90), self.add(STAGE, 0, is_future=False), shirt}
        self.assertEqual(set(self.account.get_transactions_descendant_this_year()), shown)
        self.assertEqual(self.account.balance, -190)
