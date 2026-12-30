"""
Personal details of a member. They live in ORIS, which everybody reads them from. The IS shows them, sends the changes
back and keeps a copy only of those it already had: the name, the e-mail and the SI card.
"""
import logging
import re
import typing

from django import forms
from django.utils.translation import gettext_lazy as _

from orienteering_accounts.account.models import Account
from orienteering_accounts.oris.client import ORISClient
from orienteering_accounts.oris.models import ClubMember

logger = logging.getLogger(__name__)

COUNTRIES = [('CZ', _('Česko')), ('SK', _('Slovensko')), ('PL', _('Polsko')), ('AT', _('Rakousko')), ('DE', _('Německo'))]
SI_SPORTS = [(0, _('Všechny sporty')), (1, 'OB'), (2, 'LOB'), (3, 'MTBO'), (4, 'Trail-O')]
SI_TYPES = [(0, _('Neuvedeno')), (1, _('Kontaktní')), (2, _('Bezkontaktní')), (3, _('Bezkontaktní, jen BS11')), (5, 'ToePunch')]

ADDRESS = ('street', 'city', 'zip_code', 'country')


def _text(label, max_length: int, required=True, **attrs) -> forms.CharField:
    return forms.CharField(label=label, max_length=max_length, required=required, widget=forms.TextInput(attrs=attrs))


class PersonalDataForm(forms.Form):
    """Names and the e-mail are only for the administrators: the e-mail decides who can log in as the member."""

    ADMIN_FIELDS = ('first_name', 'last_name', 'email')

    first_name = _text(_('Křestní jméno'), 50)
    last_name = _text(_('Příjmení'), 50)
    email = forms.EmailField(label=_('E-mail'))
    phone = _text(_('Telefon'), 30, required=False, type='tel', autocomplete='tel')
    street = _text(_('Ulice a číslo popisné'), 100, autocomplete='street-address')
    city = _text(_('Město'), 100, autocomplete='address-level2')
    zip_code = _text(_('PSČ'), 10, autocomplete='postal-code')
    country = forms.ChoiceField(label=_('Země'), choices=COUNTRIES)
    si = _text(_('SI čip 1'), 10, required=False, inputmode='numeric')
    si_type = forms.TypedChoiceField(label=_('Typ čipu 1'), choices=SI_TYPES, coerce=int)
    si_sport = forms.TypedChoiceField(label=_('Čip 1 pro'), choices=SI_SPORTS, coerce=int)
    si2 = _text(_('SI čip 2'), 10, required=False, inputmode='numeric')
    si_type2 = forms.TypedChoiceField(label=_('Typ čipu 2'), choices=SI_TYPES, coerce=int)
    si_sport2 = forms.TypedChoiceField(label=_('Čip 2 pro'), choices=SI_SPORTS, coerce=int)
    si3 = _text(_('SI čip 3'), 10, required=False, inputmode='numeric')
    si_type3 = forms.TypedChoiceField(label=_('Typ čipu 3'), choices=SI_TYPES, coerce=int)
    si_sport3 = forms.TypedChoiceField(label=_('Čip 3 pro'), choices=SI_SPORTS, coerce=int)

    def __init__(self, *args, member: ClubMember, is_admin: bool, **kwargs):
        super().__init__(*args, initial=member.dict(include=set(self.base_fields)), **kwargs)
        if not is_admin:
            for name in self.ADMIN_FIELDS:
                del self.fields[name]
        for name, field in self.fields.items():
            # A value that we do not offer stays as it is
            if isinstance(field, forms.ChoiceField) and self.initial[name] not in dict(field.choices):
                field.choices = [(self.initial[name], self.initial[name] or '-'), *field.choices]

    @property
    def rows(self) -> typing.List[typing.List[forms.BoundField]]:
        rows = (('first_name', 'last_name'), ('email', 'phone'), ('street',), ('zip_code', 'city', 'country'),
                ('si', 'si_type', 'si_sport'), ('si2', 'si_type2', 'si_sport2'), ('si3', 'si_type3', 'si_sport3'))
        return [[self[name] for name in row if name in self.fields] for row in rows]

    def clean(self):
        cleaned_data = super().clean()
        # Only what the person has changed is checked, an old value from ORIS must not block the others
        phone = cleaned_data.get('phone')
        if phone and 'phone' in self.changed_data and not re.fullmatch(r'\+?\d{9,15}', re.sub(r'[\s/-]', '', phone)):
            self.add_error('phone', _('Zadej telefon jako číslo, například +420 777 123 456.'))
        for name in ('si', 'si2', 'si3'):
            if cleaned_data.get(name) and name in self.changed_data and not re.fullmatch(r'[0-9]+', cleaned_data[name]):
                self.add_error(name, _('Číslo čipu se skládá jen z číslic.'))
        return cleaned_data

    @property
    def changes(self) -> dict:
        return {name: self.cleaned_data[name] for name in self.changed_data}


def load_member(account: Account) -> typing.Optional[ClubMember]:
    """The details as they are in ORIS right now. The list kept in the cache can be an hour old."""
    ORISClient.invalidate_club_members_cache()
    return ORISClient.get_club_member(account.oris_id)


def _comparable(value) -> str:
    return re.sub(r'\s', '', str(value)).lower()


def save_to_oris(account: Account, member: ClubMember, changes: dict) -> typing.List[str]:
    """
    Sends the changes to ORIS and returns the fields that ORIS did not take. Whether it took them is read back
    from ORIS, its answer to the change alone is not a proof.
    """
    changes = dict(changes)
    if any(name in changes for name in ADDRESS):
        # The point on the map belongs to the old address
        changes.update(address_gps_lat=0, address_gps_lon=0)
    ORISClient.edit_person(member, changes)

    saved = load_member(account)
    if saved is None:
        raise ValueError('The member is missing in ORIS after the change')
    copy_to_account(account, saved)
    return [
        name for name in changes
        if not name.startswith('address_gps') and _comparable(getattr(saved, name)) != _comparable(changes[name])
    ]


def copy_to_account(account: Account, member: ClubMember):
    """The same values would come with the nightly import."""
    emails_before = [account.email, account.email2]
    account.first_name, account.last_name, account.si = member.first_name, member.last_name, member.si
    account.email = member.email or None
    account.save(update_fields=['first_name', 'last_name', 'si', 'email'])
    try:
        account.update_google_workspace_emails(emails_before)
    except Exception:
        # ORIS already has the new address, the change must not be lost because of Google
        logger.exception(f'Google group was not updated after the change of the e-mail of {account.registration_number}')
