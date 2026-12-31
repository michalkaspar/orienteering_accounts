"""What the members write about transport to the club note in ORIS, e.g. "Bus ano, ubytování ano" or "AUTO +8"."""
import re
import typing
import unicodedata
from dataclasses import dataclass

CAR_SEATS = 5
VAN_SEATS = 9

NO_TRANSPORT = re.compile(
    r'\b(bus|autobus|doprava|dopravu|odvoz)\s*[:\-]?\s*(ne|nechci|nepotrebuji|nepotrebuju|vlastni|individualni)\b'
    r'|\bbez dopravy\b|\bvlastni(m)? (doprava|dopravu|dopravou|auto|autem|ose|osu)\b|\b(po|na) vlastni (ose|osu)\b'
    r'|^(ne|vlastni)\b|\bauto s (tat|mam|rodic)'
)
TRANSPORT = re.compile(
    r'\b(bus|autobus|autobusem|busem|dopravu|odvoz|dodavkou)\b|\bdoprava\s*[:\-]?\s*(ano|prosim)|\bspolecn\w+'
    r'|^(ano|vse ano)\b|\bna ubyt\w+|^ze? \w+ do \w+'
)
NO_CAR = re.compile(r'\b(auto|autem|ridit|ridic|dodavku)\s*[:\-]?\s*ne\b|\b(nemam|nemuzu|nemohu|nevezmu|bez)\b[^,;.]*\b(aut\w|ridit)')
CAR = re.compile(r'\b(auto|autem|dodavku|ridit|ridic|ridicka)\b')
VAN = re.compile(r'\bdodavku\b')
# "+8", "8 míst", "místa 3"
SEATS = re.compile(r'\+\s*(\d)\b|\b(\d)\s*(?:volna |volnych )?(?:mist|lid|osob|sedad)|\bmist\w*\s*[:\-]?\s*(\d)\b')


@dataclass
class TransportNote:
    wants_transport: typing.Optional[bool] = None  # None = the note does not say
    can_drive: bool = False
    seats: int = CAR_SEATS  # with the driver


def parse_note(note: typing.Optional[str]) -> TransportNote:
    text = unicodedata.normalize('NFKD', (note or '').lower())
    text = re.sub(r'\s+', ' ', ''.join(c for c in text if not unicodedata.combining(c))).strip(' -.')
    parsed = TransportNote()

    if CAR.search(text) and not NO_CAR.search(text):
        seats = SEATS.search(text)
        if seats:
            parsed.seats = int(next(filter(None, seats.groups()))) + 1
        elif VAN.search(text):
            parsed.seats = VAN_SEATS
        # Somebody going in their own car does not offer it, unless they write how many people fit in
        parsed.can_drive = bool(seats) or not NO_TRANSPORT.search(text)

    if parsed.can_drive or (TRANSPORT.search(text) and not NO_TRANSPORT.search(text)):
        parsed.wants_transport = True
    elif NO_TRANSPORT.search(text):
        parsed.wants_transport = False
    return parsed
