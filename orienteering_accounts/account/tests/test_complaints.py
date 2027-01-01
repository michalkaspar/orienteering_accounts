from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from model_bakery import baker

from orienteering_accounts.account.models import Account, Permission, Transaction, TransactionComplaint


@override_settings(PAYMENT_COMPLAINT_SEND_TO=['roman@example.com'], PROJECT_DOMAIN='is.example.com')
class ComplaintTestCase(TestCase):

    def setUp(self):
        for name in ('send_debts_payment_info_email', 'remove_entry_rights_in_oris'):
            mock.patch.object(Account, name).start()
        self.addCleanup(mock.patch.stopall)
        self.member = baker.make(
            Account, registration_number='TZL8001', oris_id=7, first_name='Chuck', last_name='Norris',
            email='chuck@example.com', email2='', is_active=True)
        role = baker.make('account.Role')
        for code in ('edit_transaction', 'view_account'):
            role.permissions.add(Permission.objects.get_or_create(code=code, defaults={'name': code})[0])
        self.admin = baker.make(
            Account, registration_number='TZL8002', oris_id=8, first_name='Ada', last_name='Správná',
            email='ada@example.com', role=role, is_active=True)
        self.payment = self._payment(self.member, note='Dres')
        self.url = reverse('accounts:complaint_add', args=[self.member.key, self.payment.pk])
        self.payments_url = reverse('accounts:transactions', args=[self.member.key])

    def _payment(self, account, **kwargs):
        return baker.make(Transaction, **{
            'account': account, 'amount': Decimal(-300), 'purpose': Transaction.TransactionPurpose.OTHER, **kwargs})

    def _complain(self, message='Na <b>závodě</b> jsem nebyl'):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.url, {'message': message}, follow=True)

    def _answer(self, answer='Opraveno.'):
        self.client.force_login(self.admin)
        complaint = TransactionComplaint.objects.get()
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(
                reverse('accounts:complaint_answer', args=[complaint.pk]), {'answer': answer}, follow=True)

    def test_every_row_has_the_link(self):
        other = self._payment(self.member)
        response = self.client.get(self.payments_url)
        self.assertContains(response, self.url, count=1)
        self.assertContains(response, reverse('accounts:complaint_add', args=[self.member.key, other.pk]), count=1)

    def test_complaint_is_saved_and_sent(self):
        response = self._complain()
        self.assertRedirects(response, self.payments_url)
        self.assertContains(response, 'Reklamace čeká na odpověď')
        self.assertNotContains(response, 'Reklamovat platbu')
        complaint = TransactionComplaint.objects.get()
        self.assertEqual((complaint.account, complaint.transaction), (self.member, self.payment))
        self.assertEqual((complaint.title, complaint.amount), ('Jiné: Dres', Decimal(-300)))
        message, = mail.outbox
        self.assertEqual(message.to, ['roman@example.com'])
        self.assertEqual(message.reply_to, ['chuck@example.com'])
        html = message.alternatives[0][0]
        self.assertIn('https://is.example.com' + reverse('accounts:complaint_answer', args=[complaint.pk]), html)
        self.assertIn('Na &lt;b&gt;závodě&lt;/b&gt; jsem nebyl', html)

    def test_empty_message_is_refused(self):
        self._complain('  ')
        self.assertFalse(TransactionComplaint.objects.exists())
        self.assertEqual(mail.outbox, [])

    def test_second_complaint_waits_for_the_answer(self):
        self._complain()
        self.assertContains(self._complain(), 'už je reklamovaná')
        self.assertEqual(TransactionComplaint.objects.count(), 1)
        self.assertEqual(len(mail.outbox), 1)
        self._answer()
        self._complain('Pořád nesedí')
        self.assertEqual(TransactionComplaint.objects.count(), 2)
        self.assertContains(self.client.get(self.payments_url), 'Reklamace čeká na odpověď')

    def test_payment_of_somebody_else(self):
        payment = self._payment(self.admin)
        url = reverse('accounts:complaint_add', args=[self.member.key, payment.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url, {'message': 'x'}).status_code, 404)

    def test_answer(self):
        self._complain()
        mail.outbox.clear()
        self.assertRedirects(self._answer(), reverse('accounts:complaints'))
        complaint = TransactionComplaint.objects.get()
        self.assertIsNotNone(complaint.answered)
        self.assertEqual(complaint.answered_by, 'Ada Správná')
        message, = mail.outbox
        self.assertEqual((message.to, message.reply_to), (['chuck@example.com'], ['roman@example.com']))
        self.assertIn('Opraveno.', message.body)
        self.assertContains(self.client.get(self.payments_url), 'Reklamace vyřízena')
        self.assertContains(self.client.get(self.url), 'Opraveno.')
        self._answer('Jinak')
        complaint.refresh_from_db()
        self.assertEqual(complaint.answer, 'Opraveno.')
        self.assertEqual(len(mail.outbox), 1)

    def test_answer_to_a_member_without_email(self):
        self._complain()
        mail.outbox.clear()
        Account.objects.filter(pk=self.member.pk).update(email=None)
        self.assertContains(self._answer(), 'nemá v ISu e-mail')
        self.assertEqual(mail.outbox, [])

    def test_only_for_those_who_edit_payments(self):
        self._complain()
        urls = [reverse('accounts:complaints'),
                reverse('accounts:complaint_answer', args=[TransactionComplaint.objects.get().pk])]
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.member)
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.admin)
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 200)

    def test_complaint_stays_when_the_payment_is_deleted(self):
        self._complain()
        self.payment.delete()
        complaint = TransactionComplaint.objects.get()
        self.assertEqual((complaint.transaction, complaint.amount), (None, Decimal(-300)))
        self.assertRedirects(self._answer(), reverse('accounts:complaints'))

    def test_broken_mail_server(self):
        with mock.patch.object(TransactionComplaint, 'send_to_administrators', side_effect=OSError):
            self.assertEqual(self._complain().status_code, 200)
        self.assertTrue(TransactionComplaint.objects.exists())

    def test_account_page_has_the_link_only_for_its_owner(self):
        self._payment(self.admin)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse('accounts:detail', args=[self.admin.pk])), 'Reklamovat platbu')
        self.assertNotContains(
            self.client.get(reverse('accounts:detail', args=[self.member.pk])), 'Reklamovat platbu')

    def test_race_with_other_costs(self):
        entry = baker.make('entry.Entry', account=self.member, event__name='Mistrovství', event__date=timezone.now())
        for purpose, amount in (('ENTRY', -200), ('ENTRY_OTHER', -150)):
            self.payment = self._payment(
                self.member, purpose=purpose, amount=Decimal(amount), origin_entry=entry)
            if purpose == 'ENTRY':
                self.url = reverse('accounts:complaint_add', args=[self.member.key, self.payment.pk])
        self._complain()
        complaint = TransactionComplaint.objects.get()
        self.assertEqual(complaint.amount, Decimal(-350))
        self.assertIn('Mistrovství', complaint.title)

    def test_old_payment(self):
        self.assertNotContains(self.client.get(self.url), 'termín pro reklamaci')
        Transaction.objects.filter(pk=self.payment.pk).update(created=timezone.now() - timedelta(days=31))
        self.assertContains(self.client.get(self.url), 'termín pro reklamaci')
        self._complain()
        self.assertTrue(TransactionComplaint.objects.get().is_late)
