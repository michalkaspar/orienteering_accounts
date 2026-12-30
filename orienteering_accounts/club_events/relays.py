"""Rules for the relay teams. They only warn the leader, the organizer has the last word."""
import re
import typing

from django.utils.translation import gettext as _

OK, WAITING, WRONG = 'ok', 'waiting', 'wrong'
VETERAN_LIMIT = 100  # D105, H135...: the number is the lowest sum of the ages
JUNIOR_LIMIT = 21

CATEGORY = re.compile(r'^([DH]{1,2})\s*(\d+)')


class TeamCheck(typing.NamedTuple):
    state: str
    message: str


def is_relay_category(name: str) -> bool:
    return bool(CATEGORY.match(name)) or name.upper().startswith('MIX')


def check_team(category: str, runners: list, legs: int) -> TeamCheck:
    """Runners are sign-ups, they know their age and gender."""
    match = CATEGORY.match(category)
    gender, limit = (match[1], int(match[2])) if match else ('', 0)
    missing = legs - len(runners)
    ages = sum(runner.age for runner in runners)

    if gender == 'D' and any(runner.gender == 'M' for runner in runners):
        return TeamCheck(WRONG, _('V dívčí a ženské kategorii je muž.'))

    if 0 < limit < JUNIOR_LIMIT:
        too_old = next((runner for runner in runners if runner.age > limit), None)
        if too_old:
            return TeamCheck(WRONG, _('%(name)s je na %(category)s nad věkovým limitem.') % {
                'name': too_old.name, 'category': category})

    if missing > 0:
        people = _('člověk') if missing == 1 else _('lidi') if missing < 5 else _('lidí')
        message = _('Chybí %(count)s %(people)s') % {'count': missing, 'people': people}
        if limit > VETERAN_LIMIT and runners:
            message += _(', zatím dohromady %(ages)s let') % {'ages': ages}
        return TeamCheck(WAITING, message)

    if limit > VETERAN_LIMIT:
        values = {'ages': ages, 'category': category, 'missing': limit - ages}
        if ages < limit:
            return TeamCheck(WRONG, _('Dohromady %(ages)s let, na %(category)s chybí %(missing)s') % values)
        return TeamCheck(OK, _('Dohromady %(ages)s let, stačí na %(category)s') % values)

    return TeamCheck(OK, _('Štafeta je kompletní'))
