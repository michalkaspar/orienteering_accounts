import typing
from datetime import date
from decimal import Decimal, InvalidOperation

from crispy_forms.helper import FormHelper
from crispy_forms.layout import Layout, ButtonHolder, Submit
from django import forms
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from orienteering_accounts.account.models import Account, Transaction
from orienteering_accounts.entry.models import Entry, EntryCost
from orienteering_accounts.event.models import Event, EventLeaderRule, EventPaymentOrder, SharedCost
from orienteering_accounts.event.settlement import Settlement
from orienteering_accounts.oris import choices as oris_choices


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


class LeaderRuleForm(forms.ModelForm):

    class Meta:
        model = EventLeaderRule
        fields = ('position', 'level', 'region', 'leader')
        widgets = {'position': forms.HiddenInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['position'].required = False
        self.fields['level'].choices = [('', _('jakákoli')), *oris_choices.LEVELS]
        self.fields['region'].choices = [('', _('jakákoli')), *oris_choices.REGIONS]
        self.fields['leader'].queryset = Account.objects.order_by('-leader_priority', 'last_name', 'first_name')
        self.fields['leader'].empty_label = _('nikdo')
        for name in ('level', 'region', 'leader'):
            self.fields[name].widget.attrs.update({'class': 'form-select', 'aria-label': self.fields[name].label})

    def clean_position(self):
        return self.cleaned_data['position'] or 0

    def has_changed(self):
        # A new rule for everybody without a leader has nothing filled in, but it was added on purpose
        return True


LeaderRuleFormSet = forms.modelformset_factory(EventLeaderRule, form=LeaderRuleForm, extra=0, can_delete=True)


def without_zeros(number: Decimal) -> str:
    return f'{number.normalize():f}'


class EventPaymentForm(forms.Form):
    bank_transaction = forms.IntegerField()
    amount = forms.DecimalField(max_digits=9, decimal_places=2, min_value=Decimal('0.01'))


class EventPaymentOrderForm(forms.Form):
    kind = forms.ChoiceField(choices=EventPaymentOrder.Kind.choices)
    note = forms.CharField(required=False, max_length=2000)
    seen = forms.CharField()  # the amount and the number of orders the administrator has checked
    leaders = forms.TypedMultipleChoiceField(coerce=int, required=False)
    entered = forms.TypedMultipleChoiceField(coerce=int, required=False)

    def __init__(self, *args, leaders, entered, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['leaders'].choices = [(account.pk, account) for account in leaders]
        self.fields['entered'].choices = [(account.pk, account) for account in entered]


class EventKindForm(forms.ModelForm):

    class Meta:
        model = Event
        fields = ('kind_override',)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['kind_override'].choices = Event.Kind.choices
        self.fields['kind_override'].widget.attrs['class'] = 'form-select'
        self.initial['kind_override'] = self.instance.kind

    def clean_kind_override(self):
        kind = self.cleaned_data['kind_override']
        return '' if kind == self.instance.kind_from_oris else kind


class ExchangeRateForm(forms.ModelForm):

    class Meta:
        model = Event
        fields = ('exchange_rate',)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.original_rate = self.instance.exchange_rate
        self.initial['exchange_rate'] = None if self.instance.is_exchange_rate_missing else without_zeros(self.instance.exchange_rate)
        field = self.fields['exchange_rate']
        field.error_messages['required'] = _('Doplň kurz.')
        field.widget.attrs.update({'class': 'form-control', 'step': 'any', 'min': '0'})

    def clean_exchange_rate(self):
        rate = self.cleaned_data['exchange_rate']
        if rate <= 0 or rate == 1:
            raise forms.ValidationError(_('Zadej, kolik korun je jedna jednotka cizí měny.'))
        return rate

    def _post_clean(self):
        super()._post_clean()
        if self.cleaned_data.get('exchange_rate', self.original_rate) != self.original_rate:
            self.instance.is_exchange_rate_manual = True


class EntryCheckboxes(forms.ModelMultipleChoiceField):
    widget = forms.CheckboxSelectMultiple

    def label_from_instance(self, entry: Entry) -> str:
        return entry.account.full_name


class SharedCostForm(forms.ModelForm):
    entries = EntryCheckboxes(
        queryset=Entry.objects.none(), label=_('Koho se to týká'),
        error_messages={'required': _('Vyber aspoň jednoho člověka.')},
    )

    is_in_event_currency = forms.TypedChoiceField(coerce=lambda value: value == 'True', empty_value=False, required=False, label=_('Měna'))

    class Meta:
        model = SharedCost
        fields = ('kind', 'name', 'total', 'is_in_event_currency', 'contribution', 'fixed_amount', 'nights', 'is_in_beds', 'entries')

    def __init__(self, *args, entries, event, **kwargs):
        super().__init__(*args, **kwargs)
        self.event = event
        self.fields['entries'].queryset = entries
        self.fields['kind'].choices = SharedCost.Kind.choices
        self.fields['total'].min_value = 0
        # Fields hidden for the other kinds of costs come empty
        self.fields['nights'].required = False
        for name in ('kind', 'name', 'total', 'contribution', 'fixed_amount', 'nights'):
            widget = self.fields[name].widget
            widget.attrs['class'] = 'form-select' if isinstance(widget, forms.Select) else 'form-control'
        if self.instance.total is not None:
            self.initial['total'] = without_zeros(self.instance.total)
        if event.is_in_foreign_currency:
            self.fields['total'].label = _('Celkem')
            self.fields['is_in_event_currency'].choices = [(False, 'Kč'), (True, event.currency)]
            self.fields['is_in_event_currency'].widget.attrs['class'] = 'form-select'
        else:
            self.fields['total'].widget.attrs['step'] = 1
            del self.fields['is_in_event_currency']

    def clean_nights(self):
        return self.cleaned_data['nights'] or 1

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('kind') == SharedCost.Kind.FOOD:
            cleaned_data['contribution'] = SharedCost.Contribution.RULES
        elif cleaned_data.get('contribution') == SharedCost.Contribution.FIXED and cleaned_data.get('fixed_amount') is None:
            self.add_error('fixed_amount', _('Doplň částku.'))

        total = cleaned_data.get('total')
        if total is not None:
            if cleaned_data.get('is_in_event_currency'):
                if self.event.to_czk(total) >= 10 ** 7:
                    self.add_error('total', _('Částka je moc vysoká.'))
            elif total % 1:
                self.add_error('total', _('V korunách zadej celé číslo.'))
        return cleaned_data


SharedCostFormSet = forms.inlineformset_factory(Event, SharedCost, form=SharedCostForm, extra=0, can_delete=True)


class SettlementForm:
    """
    Everything the leader fills in on the page of the bills: kind of the race, shared costs, contributions of the club
    changed for one person and notes. The amounts themselves are counted in Settlement.
    """

    def __init__(self, event: Event, data=None):
        self.event = event
        self.data = data
        entries = event.entries.select_related('account').order_by('account__last_name', 'account__first_name', 'pk')
        self.entry_ids = [entry.pk for entry in entries]
        self.kind_form = EventKindForm(data, instance=event)
        self.rate_form = ExchangeRateForm(data, instance=event) if event.is_in_foreign_currency else None
        if self.rate_form and data is not None:
            self.rate_form.is_valid()  # sets the rate of the event, the costs are converted by it
        self.costs = SharedCostFormSet(
            data, instance=event, prefix='costs', form_kwargs={'entries': entries, 'event': event},
            queryset=event.shared_costs.prefetch_related('entries'),
        )

    def is_valid(self) -> bool:
        forms_ = [self.kind_form, self.costs, *([self.rate_form] if self.rate_form else [])]
        return all([form.is_valid() for form in forms_])

    @staticmethod
    def get_key(form: SharedCostForm) -> str:
        return form.prefix

    def _get_shared_costs(self):
        """Also with a form that is not finished yet, then only the correct costs are counted."""
        for form in self.costs.forms:
            if self.data is None:
                yield self.get_key(form), form.instance, {entry.pk for entry in form.instance.entries.all()}
            elif form.is_valid() and not form.cleaned_data.get('DELETE'):
                if form.cleaned_data:
                    yield self.get_key(form), form.instance, {entry.pk for entry in form.cleaned_data['entries']}

    def _get_saved_overrides(self) -> dict:
        keys = {form.instance.pk: self.get_key(form) for form in self.costs.forms}
        return {
            (cost.entry_id, keys[cost.shared_cost_id] if cost.shared_cost_id else cost.key): cost.club_amount
            for cost in EntryCost.objects.filter(entry__event=self.event, is_manual=True)
            if not cost.shared_cost_id or cost.shared_cost_id in keys
        }

    def _get_posted_overrides(self) -> dict:
        """An amount differs from the one counted by the rules (field rule-…) only when the leader has changed it."""
        overrides = {}
        for name, value in self.data.items():
            prefix, _separator, rest = name.partition('__')
            if prefix != 'club':
                continue
            entry_id, _separator, key = rest.partition('__')
            amount, rule = self._parse_amount(value), self._parse_amount(self.data.get(f'rule__{rest}'))
            if entry_id.isdigit() and amount is not None and amount != rule:
                overrides[int(entry_id), key] = amount
        return overrides

    @staticmethod
    def _parse_amount(value) -> typing.Optional[Decimal]:
        try:
            amount = Decimal((value or '').strip())
        except InvalidOperation:
            return None
        return amount.quantize(Decimal(1)) if amount.is_finite() and abs(amount) < 10 ** 7 else None

    def get_settlement(self) -> Settlement:
        if self.data is None:
            return Settlement(self.event, self._get_shared_costs(), self._get_saved_overrides())

        self.kind_form.is_valid()  # sets the kind of the event
        notes = {
            entry_id: self.data[f'note__{entry_id}'].strip()[:255]
            for entry_id in self.entry_ids if f'note__{entry_id}' in self.data
        }
        return Settlement(self.event, self._get_shared_costs(), self._get_posted_overrides(), notes)

    @transaction.atomic
    def save(self, close: bool):
        settlement = self.get_settlement()
        self.event.save(update_fields=['kind_override', 'exchange_rate', 'is_exchange_rate_manual'])
        self.costs.save()
        settlement.save(close=close or self.event.bills_solved)
