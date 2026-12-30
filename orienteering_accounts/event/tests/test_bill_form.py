from decimal import Decimal

from django.test import TestCase
from model_bakery import baker

from orienteering_accounts.account.models import Transaction
from orienteering_accounts.entry.models import Entry
from orienteering_accounts.event.forms import EntryBillForm


class EntryBillFormTestCase(TestCase):

    def setUp(self):
        self.entry = baker.make(Entry, fee=200, additional_services=[], debt=Decimal(200))

    def _form(self, **data):
        form_data = {'debt': '200', 'other_debt': '', 'debt_note': ''}
        form_data.update(data)
        return EntryBillForm(form_data, instance=self.entry)

    def test_blank_other_debt_is_valid(self):
        form = self._form(other_debt='')
        self.assertTrue(form.is_valid(), form.errors)
        self.assertIsNone(form.cleaned_data['other_debt'])

    def test_other_debt_without_note_is_invalid(self):
        form = self._form(other_debt='50', debt_note='')
        self.assertFalse(form.is_valid())
        self.assertIn('debt_note', form.errors)

    def test_other_debt_with_note_is_valid(self):
        form = self._form(other_debt='50', debt_note='Pujceny cip')
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['other_debt'], Decimal(50))

    def test_invalid_other_debt_does_not_break_note_validation(self):
        form = self._form(other_debt='abc', debt_note='')
        self.assertFalse(form.is_valid())
        self.assertIn('other_debt', form.errors)


class EntryBillFormAdditionalServicesTestCase(TestCase):

    def setUp(self):
        self.entry = baker.make(
            Entry,
            fee=0,
            event__exchange_rate=Decimal(1),
            additional_services=[
                {'Service': {'ID': 1, 'NameCZ': 'Ubytování'}, 'TotalFee': '850'},
                {'Service': {'ID': 2, 'NameCZ': 'Oběd'}, 'TotalFee': '150'},
            ],
        )
        for note, amount in (('Ubytování', -850), ('Oběd', -150)):
            self.entry.transactions.create(
                account=self.entry.account,
                amount=Decimal(amount),
                purpose=Transaction.TransactionPurpose.ENTRY_OTHER,
                author_name='System',
                note=note,
                is_future=True,
            )

    def _save(self, debt):
        form = EntryBillForm({'debt': debt, 'other_debt': '', 'debt_note': ''}, instance=self.entry)
        self.assertTrue(form.is_valid(), form.errors)
        return form.save()

    def _service_amounts(self):
        return dict(
            self.entry.transactions.filter(
                purpose=Transaction.TransactionPurpose.ENTRY_OTHER, author_name='System'
            ).values_list('note', 'amount')
        )

    def _entry_amount(self):
        return self.entry.transactions.get(purpose=Transaction.TransactionPurpose.ENTRY).amount

    def test_other_debt_does_not_touch_service_transactions(self):
        for other_debt, note in (('40', 'Doprava'), ('60', 'Doprava a jídlo')):
            form = EntryBillForm({'debt': '1000', 'other_debt': other_debt, 'debt_note': note}, instance=self.entry)
            self.assertTrue(form.is_valid(), form.errors)
            form.save()

            self.assertEqual(self._service_amounts(), {'Ubytování': Decimal(-850), 'Oběd': Decimal(-150)})
            other = self.entry.transactions.filter(
                purpose=Transaction.TransactionPurpose.ENTRY_OTHER
            ).exclude(author_name='System').get()
            self.assertEqual((other.amount, other.note, other.account), (-Decimal(other_debt), note, self.entry.account))

    def test_zero_debt_deletes_service_transactions(self):
        self._save('0')
        self.assertEqual(self._service_amounts(), {})
        self.assertEqual(self._entry_amount(), Decimal(0))

    def test_debt_below_services_sum_reduces_service_transactions(self):
        self._save('500')
        self.assertEqual(self._service_amounts(), {'Ubytování': Decimal(-425), 'Oběd': Decimal(-75)})
        self.assertEqual(self._entry_amount(), Decimal(0))

    def test_reduced_service_transactions_sum_to_debt(self):
        self._save('333')
        self.assertEqual(sum(self._service_amounts().values()), Decimal(-333))

    def test_debt_above_services_sum_keeps_service_transactions(self):
        self._save('1200')
        self.assertEqual(self._service_amounts(), {'Ubytování': Decimal(-850), 'Oběd': Decimal(-150)})
        self.assertEqual(self._entry_amount(), Decimal(-200))
        self.assertFalse(self.entry.transactions.filter(is_future=True).exists())

    def test_raising_debt_restores_service_transactions(self):
        self._save('0')
        self._save('1000')
        self.assertEqual(self._service_amounts(), {'Ubytování': Decimal(-850), 'Oběd': Decimal(-150)})
        self.assertEqual(self._entry_amount(), Decimal(0))

    def test_saved_zero_debt_is_shown_as_initial(self):
        self._save('0')
        form = EntryBillForm(instance=Entry.objects.get(pk=self.entry.pk))
        self.assertEqual(form.initial['debt'], Decimal(0))
