import re
import typing

from django.db import models
from django.utils.translation import gettext_lazy as _

DRIVER = 'Řídím a vezmu další'
TRANSPORT = ['Pojedu s klubem', DRIVER, 'Vlastní doprava']
RELAY_CATEGORIES = ['D18', 'H18', 'D21', 'H21', 'D105', 'H105', 'H135', 'Podle potřeby']

MAX_OPTIONS = 30
MAX_OPTION_LENGTH = 80
MAX_PIECES = 20


class EventKind(models.TextChoices):
    TRAINING = 'training', _('Trénink')
    TRIP = 'trip', _('Výjezd')
    SOCIAL = 'social', _('Společenská akce')
    ORGANIZING = 'organizing', _('Pořádání závodu')
    RELAY = 'relay', _('Štafety z ORISu')
    SALE = 'sale', _('Objednávka (oblečení…)')


class QuestionKind(models.TextChoices):
    CATEGORY = 'category', _('Kategorie nebo trať')
    TRANSPORT = 'transport', _('Doprava')
    LODGING = 'lodging', _('Nocleh')
    FOOD = 'food', _('Společné jídlo')
    PROGRAMME = 'programme', _('Části programu')
    JOB = 'job', _('S čím pomůžeš')
    GOODS = 'goods', _('Zboží, počty kusů')


# Any number of the options may be chosen, also none
MULTIPLE = [QuestionKind.LODGING, QuestionKind.FOOD, QuestionKind.PROGRAMME, QuestionKind.GOODS]

DEFAULT_OPTIONS = {
    QuestionKind.CATEGORY: ['T1', 'T2', 'T3'],
    QuestionKind.TRANSPORT: TRANSPORT,
    QuestionKind.LODGING: ['pátek–sobota', 'sobota–neděle'],
    QuestionKind.FOOD: ['sobota večeře', 'neděle snídaně'],
    QuestionKind.PROGRAMME: ['odpolední program', 'večerní posezení'],
    QuestionKind.JOB: ['Start', 'Cíl', 'Parkování', 'Občerstvení', 'Kam bude potřeba'],
    QuestionKind.GOODS: ['Tričko S – 400 Kč', 'Tričko M – 400 Kč', 'Tričko L – 400 Kč'],
}

TRIP_QUESTIONS = [QuestionKind.CATEGORY, QuestionKind.TRANSPORT, QuestionKind.LODGING, QuestionKind.FOOD]
DEFAULT_QUESTIONS = {
    EventKind.TRAINING: [QuestionKind.CATEGORY],
    EventKind.TRIP: TRIP_QUESTIONS,
    EventKind.SOCIAL: [QuestionKind.PROGRAMME],
    EventKind.ORGANIZING: [QuestionKind.JOB, QuestionKind.FOOD],
    EventKind.RELAY: TRIP_QUESTIONS,
    EventKind.SALE: [QuestionKind.GOODS],
}


def get_default_options(event_kind: str, question_kind: str) -> list:
    if event_kind == EventKind.RELAY and question_kind == QuestionKind.CATEGORY:
        return RELAY_CATEGORIES
    return DEFAULT_OPTIONS[question_kind]


def split_options(text: str) -> list:
    """Options separated by commas or lines. The comma in a number, "T3 (4,5 km)", does not separate."""
    options = (' '.join(option.split()) for option in re.split(r'(?<!\d),|,(?!\d)|\n', text))
    return list(dict.fromkeys(option for option in options if option))


PRICE = re.compile(r'(\d+) ?Kč\)?$')
# "Boty 38 350 Kč": 350, or 38 350? The same for "1 500 Kč" and "99,50 Kč"
UNCLEAR_PRICE = re.compile(r'\d[ .,]\d+ ?Kč\)?$')


def get_option_price(option: str) -> int:
    """The price is written at the end of the option: "Tričko M – 400 Kč"."""
    match = PRICE.search(option)
    return int(match.group(1)) if match else 0


def find_unclear_price(options: typing.Iterable[str]) -> typing.Optional[str]:
    return next((option for option in options if UNCLEAR_PRICE.search(option)), None)
