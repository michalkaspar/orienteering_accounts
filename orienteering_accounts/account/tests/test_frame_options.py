import jwt
from django.test import TestCase, override_settings
from django.urls import reverse
from model_bakery import baker


class FrameOptionsTestCase(TestCase):

    def test_ordinary_pages_cannot_be_framed(self):
        for url in ('/login/', '/privacy-policy/', '/sprint-relays/export/x'):
            self.assertEqual(self.client.get(url)['X-Frame-Options'], 'DENY', url)

    @override_settings(API_SECRET='test-secret')
    def test_embedded_account_can_be_framed(self):
        baker.make('account.Account', registration_number='TZL0001')
        token = jwt.encode({'registration_number': 'TZL0001'}, 'test-secret', algorithm='HS256')

        response = self.client.get(reverse('accounts:embedded'), {'auth': token})

        self.assertEqual(response.status_code, 200)
        self.assertNotIn('X-Frame-Options', response)

    def test_account_transactions_can_be_framed(self):
        account = baker.make('account.Account', registration_number='TZL0001')

        response = self.client.get(reverse('accounts:transactions', args=[account.key]))

        self.assertEqual(response.status_code, 200)
        self.assertNotIn('X-Frame-Options', response)
