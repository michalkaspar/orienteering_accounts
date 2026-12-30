from decimal import Decimal

from crispy_forms.helper import FormHelper
from crispy_forms.layout import Layout, ButtonHolder, Submit
from django import forms
from datetime import date

from django.core.exceptions import ValidationError
from django.forms import modelformset_factory

from orienteering_accounts.account.models import Account, Transaction
from orienteering_accounts.entry.models import Entry
from orienteering_accounts.event.models import Event


class EventForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['leader'].queryset = Account.objects.order_by('-leader_priority', 'last_name', 'first_name')
        self.helper = FormHelper()
        self.helper.layout = Layout(
            'handled',
            'leader',
            ButtonHolder(
                Submit('save', 'Uložit', css_class='btn btn-success'),
                css_class="modal-footer"
            )
        )

    def read_only(self):
        return self.instance.date <= date.today()

    def is_valid(self):
        if not super().is_valid():
            return False
        return self.instance.handled or self.instance.leader is None

    def save(self, commit=True):
        if 'handled' in self.changed_data and not self.cleaned_data['handled']:
            self.instance.handled_disabled = True
            Transaction.objects.filter(
                origin_entry__event=self.instance,
                is_future=True,
            ).delete()
        return super().save(commit=commit)

    class Meta:
        model = Event
        fields = ['handled', 'leader']
        labels = {'handled': 'Zpracovávat v ISu', 'leader': 'Vedoucí'}


class EntryBillForm(forms.ModelForm):

    class Meta:
        model = Entry
        fields = ('debt', 'other_debt', 'debt_note')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['other_debt'].required = False
        if not self.is_bound:
            if self.instance.debt is not None:
                self.initial['debt'] = self.instance.debt
            else:
                self.initial['debt'] = self.instance.debt_init

                if not self.instance.services_only and not (self.instance.event.is_stage or self.instance.event.is_multi_stage) and self.instance.event.did_not_start(self.instance.account.registration_number):
                    self.initial['debt_note'] = 'Neúčast na závodě.'

            if not self.instance.other_debt:
                self.initial['other_debt'] = Decimal(0)

    def clean_debt_note(self):
        other_debt = self.cleaned_data.get('other_debt')
        debt_note = self.cleaned_data['debt_note']
        if other_debt and not debt_note:
            raise ValidationError("Je nutné vyplnit poznámku, pokud jsou vyplněny další náklady.")

        return debt_note

    def _save_additional_services_transactions(self, entry):
        services_sum = entry.additional_services_cost_sum
        service_transactions = entry.transactions.filter(
            purpose=Transaction.TransactionPurpose.ENTRY_OTHER,
            account=entry.account,
            author_name="System"
        )

        if services_sum and not entry.debt:
            # Zero debt waives the additional services as well
            service_transactions.delete()
            return

        services = Entry.aggregate_additional_services_by_id(entry.additional_services)
        reduced = entry.debt < services_sum
        paid_services = [service for service in services.values() if service['total_fee']]
        # Debt lower than the services sum is split among the services proportionally
        remaining = entry.event.to_czk(entry.debt)
        unused = list(service_transactions.order_by('id'))

        for service in services.values():
            if not reduced or not service['total_fee']:
                amount = entry.event.to_czk(service['total_fee'])
            elif service is paid_services[-1]:
                # Last service takes the rounding remainder
                amount = remaining
            else:
                amount = entry.event.to_czk(service['total_fee'] * entry.debt / services_sum)
                remaining -= amount

            transaction = next((t for t in unused if t.note == service['name']), None)
            if transaction:
                unused.remove(transaction)
                transaction.amount = -amount
                transaction.is_future = False
                transaction.save(update_fields=['amount', 'is_future'])
            else:
                # Case when the service was waived by zero debt before
                entry.transactions.create(
                    account=entry.account,
                    amount=-amount,
                    purpose=Transaction.TransactionPurpose.ENTRY_OTHER,
                    author_name="System",
                    note=service['name'],
                    is_future=False
                )

        service_transactions.filter(pk__in=[t.pk for t in unused]).update(
            is_future=False
        )

    def save(self, *args, **kwargs):
        entry = super().save(*args, **kwargs)
        entry.transactions.update_or_create(
            purpose=Transaction.TransactionPurpose.ENTRY,
            account=entry.account,
            defaults=dict(
                amount=-entry.event.to_czk(max(entry.debt - entry.additional_services_cost_sum, Decimal(0))),
                is_future=False,
                author_name=entry.event.leader.full_name if entry.event.leader else ''
            ),
        )
        if entry.other_debt and entry.other_debt > Decimal(0):
            # Additional services have the same purpose, only their author is always "System"
            Transaction.objects.exclude(author_name="System").update_or_create(
                origin_entry=entry,
                purpose=Transaction.TransactionPurpose.ENTRY_OTHER,
                account=entry.account,
                defaults=dict(
                    amount=-entry.event.to_czk(entry.other_debt),
                    note=entry.debt_note,
                    author_name=entry.event.leader.full_name if entry.event.leader else ''
                )
            )
        else:
            # Case when other debt is deleted
            entry.transactions.filter(
                purpose=Transaction.TransactionPurpose.ENTRY_OTHER,
                account=entry.account
            ).exclude(
                author_name="System"
            ).delete()

        # Additional services
        self._save_additional_services_transactions(entry)

        return entry


EventEntryBillFormSet = modelformset_factory(Entry, fields=['debt', 'other_debt', 'debt_note'], form=EntryBillForm, extra=0)
