import re

from django.db import models
from django.utils.translation import gettext_lazy as _

DRIVER = 'Řídím a vezmu další'
TRANSPORT = ['Pojedu s klubem', DRIVER, 'Vlastní doprava']
RELAY_CATEGORIES = ['D18', 'H18', 'D21', 'H21', 'D105', 'H105', 'H135', 'Podle potřeby']

MAX_OPTIONS = 30
MAX_OPTION_LENGTH = 80


class EventKind(models.TextChoices):
    TRAINING = 'training', _('Trénink')
    TRIP = 'trip', _('Výjezd')
    SOCIAL = 'social', _('Společenská akce')
    ORGANIZING = 'organizing', _('Pořádání závodu')
    RELAY = 'relay', _('Štafety z ORISu')


class QuestionKind(models.TextChoices):
    CATEGORY = 'category', _('Kategorie nebo trať')
    TRANSPORT = 'transport', _('Doprava')
    LODGING = 'lodging', _('Nocleh')
    FOOD = 'food', _('Společné jídlo')
    PROGRAMME = 'programme', _('Části programu')
    JOB = 'job', _('S čím pomůžeš')


# Any number of the options may be chosen, also none
MULTIPLE = [QuestionKind.LODGING, QuestionKind.FOOD, QuestionKind.PROGRAMME]

DEFAULT_OPTIONS = {
    QuestionKind.CATEGORY: ['T1', 'T2', 'T3'],
    QuestionKind.TRANSPORT: TRANSPORT,
    QuestionKind.LODGING: ['pátek–sobota', 'sobota–neděle'],
    QuestionKind.FOOD: ['sobota večeře', 'neděle snídaně'],
    QuestionKind.PROGRAMME: ['odpolední program', 'večerní posezení'],
    QuestionKind.JOB: ['Start', 'Cíl', 'Parkování', 'Občerstvení', 'Kam bude potřeba'],
}

TRIP_QUESTIONS = [QuestionKind.CATEGORY, QuestionKind.TRANSPORT, QuestionKind.LODGING, QuestionKind.FOOD]
DEFAULT_QUESTIONS = {
    EventKind.TRAINING: [QuestionKind.CATEGORY, QuestionKind.TRANSPORT],
    EventKind.TRIP: TRIP_QUESTIONS,
    EventKind.SOCIAL: [QuestionKind.PROGRAMME],
    EventKind.ORGANIZING: [QuestionKind.JOB, QuestionKind.FOOD],
    EventKind.RELAY: TRIP_QUESTIONS,
}


def get_default_options(event_kind: str, question_kind: str) -> list:
    if event_kind == EventKind.RELAY and question_kind == QuestionKind.CATEGORY:
        return RELAY_CATEGORIES
    return DEFAULT_OPTIONS[question_kind]


def split_options(text: str) -> list:
    """Options separated by commas or lines. The comma in a number, "T3 (4,5 km)", does not separate."""
    options = (' '.join(option.split()) for option in re.split(r'(?<!\d),|,(?!\d)|\n', text))
    return list(dict.fromkeys(option for option in options if option))
