"""What the transport can be planned for: a race from ORIS with its entries, or an event of the club with its sign-ups."""
import typing
from dataclasses import dataclass
from datetime import date

from django.db.models import QuerySet

from orienteering_accounts.account.models import Account
from orienteering_accounts.club_events.models import ClubEvent, Signup
from orienteering_accounts.club_events.questions import DRIVER, QuestionKind
from orienteering_accounts.entry.models import Entry
from orienteering_accounts.event.models import Event
from orienteering_accounts.transport.models import Ride, Vehicle
from orienteering_accounts.transport.notes import CAR_SEATS, TransportNote, parse_note


@dataclass
class Person:
    source: typing.Union[Entry, Signup]
    account: typing.Optional[Account]
    name: str
    last_name: str
    category: str
    text: str  # what the person wrote about transport
    note: TransportNote
    choice: str = ''  # prefix of the form of the vehicle, OWN_TRANSPORT or nothing

    @property
    def pk(self) -> int:
        return self.source.pk

    @property
    def field_name(self) -> str:
        return f'ride__{self.pk}'

    @property
    def family(self) -> str:
        """People with the same address travel together."""
        return (self.account and self.account.email or str(self.pk)).lower()

    @property
    def ride(self) -> typing.Optional[Ride]:
        return getattr(self.source, 'ride', None)


@dataclass
class Trip:
    name: str
    date: date
    leader: typing.Optional[Account]
    vehicles: QuerySet
    people: typing.List[Person]
    owner: typing.Dict[str, typing.Union[Event, ClubEvent]]  # the field of the vehicle and its value
    person_field: str  # the field of the ride

    @property
    def is_planned(self) -> bool:
        return self.vehicles.exists() or any(person.ride for person in self.people)


def get_race_trip(event: Event) -> Trip:
    entries = event.entries.select_related('account', 'ride').order_by('account__last_name', 'account__first_name', 'pk')
    people = [
        Person(
            source=entry, account=entry.account, name=entry.account.full_name, last_name=entry.account.last_name,
            category=entry.category_name, text=entry.oris_club_note or '', note=parse_note(entry.oris_club_note),
        ) for entry in entries
    ]
    return Trip(event.name, event.date, event.leader, event.vehicles.all(), people, {'event': event}, 'entry')


def parse_answer(signup: Signup) -> TransportNote:
    """The leader may change the options of the question, only the one for the drivers has a fixed text."""
    answer = ', '.join(signup.get_answers(QuestionKind.TRANSPORT))
    if answer == DRIVER:
        return TransportNote(wants_transport=True, can_drive=True, seats=signup.seats + 1 if signup.seats else CAR_SEATS)
    if not answer:
        return parse_note(signup.note)
    return TransportNote(wants_transport=parse_note(answer).wants_transport is not False)


def get_club_trip(club_event: ClubEvent) -> Trip:
    signups = club_event.signups.select_related('account', 'ride')
    people = [
        Person(
            source=signup, account=signup.account, name=signup.name, last_name=signup.sorting_key[0],
            category=', '.join(signup.get_answers(QuestionKind.CATEGORY)),
            text=' · '.join(filter(None, [signup.get_answer_text(QuestionKind.TRANSPORT), signup.note])),
            note=parse_answer(signup),
        ) for signup in sorted(signups, key=lambda signup: signup.sorting_key)
    ]
    return Trip(
        club_event.name, club_event.starts_on, club_event.leader, club_event.vehicles.all(), people,
        {'club_event': club_event}, 'signup')
