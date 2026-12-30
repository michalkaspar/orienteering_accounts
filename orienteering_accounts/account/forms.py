import logging
from decimal import Decimal

from django import forms
from django.conf import settings
from django.core.cache import cache
from django.contrib.auth.forms import AuthenticationForm, PasswordChangeForm, SetPasswordForm
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone
from django.forms import ModelForm
from django.utils.translation import ugettext_lazy as _

from orienteering_accounts.account.models import Transaction, Role, Permission, Account, PaymentPeriod, MembershipSeason, \
    BankTransaction
from orienteering_accounts.account.tokens import build_password_link

logger = logging.getLogger(__name__)


class LoginForm(AuthenticationForm):
    error_messages = {
        **AuthenticationForm.error_messages,
        'too_many_attempts': _('Příliš mnoho špatných pokusů. Zkus to za %(minutes)s minut, nebo si nech poslat odkaz pro nové heslo.'),
    }

    def __init__(self, request=None, *args, **kwargs):
        super(LoginForm, self).__init__(request=request, *args, **kwargs)
        self.fields['username'].widget.attrs.update({
            'class': 'form-control',
            'placeholder': _('Registrační číslo')
        })
        self.fields['password'].widget.attrs.update({
            'class': 'form-control',
            'placeholder': _('Heslo')
        })

    def clean(self):
        # Registration numbers are public, so the guesses are counted for each of them
        key = f'login-failed:{self.cleaned_data.get("username", "").strip().upper()}'
        try:
            failed = cache.get(key) or 0
        except Exception:
            # Without the cache the login goes on, only the guesses are not counted
            logger.exception('Reading the counter of failed logins failed.')
            failed = 0
        if failed >= settings.LOGIN_MAX_FAILED_ATTEMPTS:
            raise forms.ValidationError(
                self.error_messages['too_many_attempts'], code='too_many_attempts',
                params={'minutes': settings.LOGIN_FAILED_ATTEMPTS_SECONDS // 60},
            )
        try:
            cleaned_data = super().clean()
        except forms.ValidationError:
            self._count_attempt(key)
            raise
        try:
            cache.delete(key)
        except Exception:
            logger.exception('Resetting the counter of failed logins failed.')
        return cleaned_data

    @staticmethod
    def _count_attempt(key):
        try:
            # cache.add sets the TTL once, incr keeps it, so the counter expires
            cache.add(key, 0, settings.LOGIN_FAILED_ATTEMPTS_SECONDS)
            cache.incr(key)
        except Exception:
            logger.exception('Counting a failed login failed.')


def _give_back(keys):
    for key in keys:
        try:
            cache.decr(key)
        except ValueError:
            # The counter expired meanwhile, nothing to give back.
            pass
        except Exception:
            # The cache is down. The counter expires on its own, the response must not change.
            logger.exception('Giving back the password link counter %s failed.', key)


class PasswordLinkRequestForm(forms.Form):
    registration_number = forms.CharField(
        label=_('Registrační číslo'),
        widget=forms.TextInput(attrs={'class': 'form-control', 'autofocus': True}),
    )

    def clean_registration_number(self):
        return self.cleaned_data['registration_number'].strip().upper()

    def save(self, request, **kwargs):
        registration_number = self.cleaned_data['registration_number']
        account = Account.objects.filter(registration_number=registration_number).first()
        if account is None or not account.email:
            return

        # cache.add sets the TTL once, incr keeps it, so every counter expires.
        # Only links that are sent count: a refused request gives back what it took.
        counters = [
            (f'password-link:{registration_number}', 60 * 60, settings.PASSWORD_LINK_MAX_PER_HOUR),
            (f'password-link-day:{registration_number}', 60 * 60 * 24, settings.PASSWORD_LINK_MAX_PER_DAY),
            ('password-link-global', 60 * 60, settings.PASSWORD_LINK_GLOBAL_MAX_PER_HOUR),
        ]
        taken = []
        try:
            for key, timeout, maximum in counters:
                cache.add(key, 0, timeout)
                taken.append(key)
                try:
                    count = cache.incr(key)
                except ValueError:
                    # The counter expired between add and incr, so it starts again.
                    cache.add(key, 0, timeout)
                    count = cache.incr(key)
                if count > maximum:
                    _give_back(taken)
                    return
        except Exception:
            # The cache is down: send nothing rather than send without limits. Same response as for
            # an unknown number, so the failure does not reveal that the number exists.
            logger.exception('Counting the password link request for %s failed.', registration_number)
            _give_back(taken)
            return

        try:
            account.send_password_link_email(build_password_link(request, account))
        except Exception:
            # A failed send does not count against the limits.
            _give_back(taken)
            # Same response as for an unknown number, so a failure does not reveal that the number exists.
            logger.exception('Sending the password link e-mail to %s failed.', registration_number)


class PaymentPeriodForm(forms.ModelForm):

    class Meta:
        model = PaymentPeriod
        fields = ['date_from', 'date_to']
        widgets = {
            'date_from': forms.DateInput(attrs={'class':'form-control', 'type':'date'}),
            'date_to': forms.DateInput(attrs={'class':'form-control', 'type':'date'})
        }


class MembershipSeasonForm(forms.ModelForm):

    class Meta:
        model = MembershipSeason
        fields = [
            'year', 'youth_max_age', 'full_fee_from_age', 'small_child_fee', 'youth_fee', 'adult_fee',
            'inactive_adult_fee', 'half_fee', 'extra_section_fee_youth', 'extra_section_fee_ob_mtbo', 'extra_section_fee_other',
            'payment_deadline', 'info_url', 'emails_from', 'emails_enabled',
        ]
        widgets = {
            'payment_deadline': forms.DateInput(format='%Y-%m-%d', attrs={'class': 'form-control', 'type': 'date'}),
            'emails_from': forms.DateInput(format='%Y-%m-%d', attrs={'class': 'form-control', 'type': 'date'}),
        }

    def clean(self):
        cleaned_data = super().clean()
        year = cleaned_data.get('year')

        for field in ('payment_deadline', 'emails_from'):
            # The variable symbol is made of the year, so nothing may be sent before it starts
            if year and cleaned_data.get(field) and cleaned_data[field].year != year:
                self.add_error(field, _('Datum musí být v roce, pro který příspěvky platí'))

        return cleaned_data


class TransactionEditForm(forms.ModelForm):

    class TransactionType(models.TextChoices):
        INCOME = 'INCOME', _('Příjem')
        COST = 'COST', _('Výdaj')

    transaction_type = forms.ChoiceField(choices=TransactionType.choices, initial=TransactionType.INCOME, label=_('Typ transakce'))

    class Meta:
        model = Transaction
        fields = ['amount', 'note', 'purpose', 'period']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and self.instance.amount < 0:
            self.initial['amount'] = self.instance.amount * -1
        self.fields['amount'].validators = [MinValueValidator(Decimal(0))]

    def clean(self):
        cleaned_data = super().clean()

        if cleaned_data['purpose'] == Transaction.TransactionPurpose.CLUB_MEMBERSHIP and not cleaned_data['period']:
            self.add_error('period', _('Je nutné zvolit období pro platbu v případě oddílového příspěvku'))

        if cleaned_data['purpose'] == Transaction.TransactionPurpose.OTHER and not cleaned_data['note']:
            self.add_error('note', _('Poznámku je nutné uvést v případě ostatních plateb'))

        if self.cleaned_data['transaction_type'] == TransactionEditForm.TransactionType.COST:
            self.cleaned_data['amount'] *= -1

        return cleaned_data


class TransactionAddForm(TransactionEditForm):

    class Meta:
        model = Transaction
        fields = ['amount', 'note', 'account', 'purpose', 'period']


class AccountEditForm(ModelForm):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.email_before = self.instance.email
        self.email2_before = self.instance.email2

    class Meta:
        model = Account
        fields = ['role', 'email', 'email2', 'is_active', 'is_inactive_member', 'is_member_without_registration',
                  'clubroom_chip_number']
        labels = {'is_active': 'Aktivní'}
        help_texts = {'email': _('Každou noc se přepíše e-mailem z ORISu. Natrvalo ho změníš v Osobních údajích.')}


class RoleForm(ModelForm):
    permissions = forms.ModelMultipleChoiceField(
        queryset=Permission.objects.all(),
        widget=forms.CheckboxSelectMultiple(),
        label=_('Práva'),
        required=False
    )

    class Meta:
        model = Role
        fields = ['name', 'permissions']


class BankTransactionAssignForm(forms.Form):
    account = forms.ModelChoiceField(
        queryset=Account.all_objects.order_by('last_name', 'first_name'),
        label=_('Člen'),
        help_text=_('Pokud jste platbu u člena už zadali ručně, nejdřív ji tam smažte, jinak se započítá dvakrát.'),
    )
    purpose = forms.ChoiceField(
        choices=[
            (BankTransaction.BankTransactionPurpose.CLUB_MEMBERSHIP.value, _('Oddílový příspěvek')),
            (BankTransaction.BankTransactionPurpose.DEBTS.value, _('Kredit na závody')),
        ],
        label=_('Účel'),
    )
    period = forms.ModelChoiceField(
        queryset=PaymentPeriod.objects.all(),
        required=False,
        label=_('Období příspěvku'),
        help_text=_('Prázdné = podle data a výše platby.'),
    )

    def __init__(self, *args, bank_transaction, **kwargs):
        super().__init__(*args, **kwargs)
        self.bank_transaction = bank_transaction
        self.fields['account'].label_from_instance = lambda account: f'{account.full_name_inv} ({account.registration_number})'

    def clean(self):
        cleaned_data = super().clean()
        account = cleaned_data.get('account')
        is_membership = cleaned_data.get('purpose') == BankTransaction.BankTransactionPurpose.CLUB_MEMBERSHIP

        if account and is_membership and not cleaned_data.get('period') and 'period' not in self.errors:
            year = timezone.localtime(self.bank_transaction.date).year
            cleaned_data['period'] = PaymentPeriod.get_for_payment(account, year, self.bank_transaction.amount)
            if not cleaned_data['period']:
                self.add_error('period', _('Pro rok platby není založené období, vyberte ho ručně.'))

        return cleaned_data
