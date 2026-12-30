from decimal import Decimal

from django.template import Context, Template
from django.test import TestCase
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.account.models import Account, Transaction


class WebDesignTestCase(TestCase):

    def setUp(self):
        self.account = baker.make(Account, is_superuser=True, last_name='Vzorová')
        self.client.force_login(self.account)

    def test_amounts(self):
        template = Template('{% load transaction %}{% transaction_amount amount %}')
        for amount, expected in ((-12350, 'amount--minus">-12\xa0350 Kč'), (500, 'amount--plus">500 Kč'), (0, 'amount">0 Kč')):
            self.assertIn(expected, template.render(Context({'amount': Decimal(amount)})))

    def test_filters_offer_all_instead_of_unknown(self):
        for url in ('accounts:list', 'events:list'):
            response = self.client.get(reverse(url))
            self.assertContains(response, 'Vše</option>')
            self.assertNotContains(response, 'Neznámé')

    def test_accounts_filtered_by_all_include_the_archived(self):
        baker.make(Account, is_active=False, last_name='Archivní')
        url = reverse('accounts:list')
        self.assertNotContains(self.client.get(url), 'Archivní')
        self.assertContains(self.client.get(url, {'is_active': 'unknown'}), 'Archivní')

    def test_transaction_deletion_leads_back_to_the_account(self):
        transaction = baker.make(Transaction, account=self.account, amount=100)
        response = self.client.get(reverse('accounts:transaction_delete', args=[transaction.pk]))
        self.assertContains(response, f'href="{reverse("accounts:detail", args=[self.account.pk])}"')

    def test_search_in_the_address_keeps_the_default_filter_of_events(self):
        response = self.client.get(reverse('events:list'), {'q': 'noc', 'sort': '-2'})
        self.assertIs(response.context['filter'].form.cleaned_data['handled'], True)
        response = self.client.get(reverse('events:list'), {'handled': 'unknown'})
        self.assertIsNone(response.context['filter'].form.cleaned_data['handled'])
