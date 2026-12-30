"""
Phones, addresses and birthdays of the people who signed up. The members' data are read from ORIS when the leader
asks for them and are not stored in our database. The personal number from ORIS is never used.
"""
import io
import logging
import typing
from datetime import date

import requests
import xlsxwriter
from django.utils.translation import gettext as _

from orienteering_accounts.club_events.models import ClubEvent, Signup
from orienteering_accounts.club_events.questions import QuestionKind
from orienteering_accounts.oris.client import ORISClient, ORISRateLimitExceeded

logger = logging.getLogger(__name__)


class Contact(typing.NamedTuple):
    signup: Signup
    phone: str = ''
    birthday: typing.Optional[date] = None
    address: str = ''


def _join_address(member) -> str:
    town = ' '.join(filter(None, (member.zip_code.strip(), member.city.strip())))
    return ', '.join(filter(None, (member.street.strip(), town)))


def get_contacts(club_event: ClubEvent) -> typing.Tuple[typing.List[Contact], bool]:
    """Contacts of all the people and whether ORIS answered. Without ORIS only the guests have their data."""
    try:
        members = ORISClient.get_club_members()
        available = bool(members)
    except (requests.RequestException, ORISRateLimitExceeded, ValueError, KeyError) as error:
        # Only the type, the text of the error contains the address with the club key
        logger.error('Loading of the club members from ORIS failed: %s', type(error).__name__)
        members, available = {}, False

    contacts = []
    for signup in club_event.people:
        if signup.is_guest:
            contacts.append(Contact(signup, signup.guest_phone, signup.guest_birthday, signup.guest_address))
            continue
        member = members.get(signup.account.oris_id)
        if member:
            contacts.append(Contact(signup, member.phone.strip(), member.birthday, _join_address(member)))
        else:
            contacts.append(Contact(signup))
    return contacts, available


def get_lodged(club_event: ClubEvent, contacts: typing.List[Contact]) -> typing.List[Contact]:
    """Who wants the lodging, or everyone when the event does not ask about it."""
    if not any(question.kind == QuestionKind.LODGING for question in club_event.ordered_questions):
        return contacts
    return [contact for contact in contacts if contact.signup.get_answers(QuestionKind.LODGING)]


def _escape(text: str) -> str:
    text = text.replace('\\', '\\\\').replace(',', '\\,').replace(';', '\\;')
    return ' '.join(text.split())


def create_vcards(contacts: typing.List[Contact]) -> str:
    """Contact file for a phone, people without a phone number are left out."""
    lines = []
    for contact in contacts:
        if not contact.phone:
            continue
        signup = contact.signup
        if signup.account:
            first_name, last_name = signup.account.first_name, signup.account.last_name
        else:
            *first_names, last_name = signup.guest_name.split()
            first_name = ' '.join(first_names)
        lines += [
            'BEGIN:VCARD', 'VERSION:3.0',
            f'N:{_escape(last_name)};{_escape(first_name)};;;',
            f'FN:{_escape(signup.name)}',
            f'ORG:{_escape(signup.guest_club or _("host") if signup.is_guest else "SKOB Zlín")}',
            f'TEL;TYPE=CELL:{_escape(contact.phone)}',
            'END:VCARD',
        ]
    return ''.join(f'{line}\r\n' for line in lines)


def create_lodging_sheet(club_event: ClubEvent, contacts: typing.List[Contact]) -> bytes:
    output = io.BytesIO()
    workbook = xlsxwriter.Workbook(output)
    sheet = workbook.add_worksheet(_('Ubytování'))
    bold = workbook.add_format({'bold': True})
    day = workbook.add_format({'num_format': 'd.m.yyyy', 'align': 'left'})

    columns = [(_('Jméno a příjmení'), 28), (_('Datum narození'), 16), (_('Adresa'), 45), (_('Nocleh'), 32)]
    for column, (label, width) in enumerate(columns):
        sheet.set_column(column, column, width)
        sheet.write_string(0, column, label, bold)

    for row, contact in enumerate(get_lodged(club_event, contacts), start=1):
        # write_string: a text that starts with "=" must not become a formula
        sheet.write_string(row, 0, contact.signup.name)
        if contact.birthday:
            sheet.write_datetime(row, 1, contact.birthday, day)
        sheet.write_string(row, 2, contact.address)
        sheet.write_string(row, 3, contact.signup.get_answer_text(QuestionKind.LODGING))

    workbook.close()
    return output.getvalue()
