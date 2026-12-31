"""Which sections the club should register each member in: what the member chose, otherwise the same as last year."""
import logging
import typing
from dataclasses import dataclass, field
from datetime import date

from django.conf import settings
from django.core.cache import cache

from orienteering_accounts.account.models import Account, MembershipSeason, Transaction
from orienteering_accounts.oris.client import ORISClient
from orienteering_accounts.sections.models import Section, SectionChoice

logger = logging.getLogger(__name__)

CACHE_KEY = 'sections_of_members:{year}'
# Whole registrations are cached by the client for an hour, this only saves going through all of them
CACHE_TIMEOUT = 10 * 60
OUTAGE_CACHE_KEY = 'sections_of_members:outage'
OUTAGE_CACHE_TIMEOUT = 60
FREE_UP_TO_AGE = 3
YOUTH_FEE_UP_TO_AGE = 14

Sections = typing.List[Section]


def get_current_year(today: date = None) -> int:
    """The registration of the next year already runs in December."""
    today = today or date.today()
    return today.year + (today.month == 12)


def get_registered(year: int) -> typing.Dict[int, typing.List[int]]:
    """Sections in ORIS by the ORIS id of the member."""
    key = CACHE_KEY.format(year=year)
    registered = cache.get(key)
    if registered is None:
        registered = {}
        for section in Section:
            for user in ORISClient.get_registered_users(year=year, sport=section.value, club_id=settings.CLUB_ID):
                registered.setdefault(user.oris_id, []).append(section.value)
        if registered:
            cache.set(key, registered, CACHE_TIMEOUT)
    return registered


def load_registrations(year: int) -> typing.Optional[typing.Tuple[dict, dict]]:
    """This year and last year. None when ORIS does not answer, and then it is not asked again for a while."""
    if cache.get(OUTAGE_CACHE_KEY):
        return None
    try:
        registered, last_year = get_registered(year), get_registered(year - 1)
    except Exception:
        logger.exception('Failed to get the registrations from ORIS')
        last_year = None
    # Nobody last year means an outage. Nobody this year is normal before the first registration.
    if not last_year:
        cache.set(OUTAGE_CACHE_KEY, True, OUTAGE_CACHE_TIMEOUT)
        return None
    return registered, last_year


@dataclass
class SectionPlan:
    account: Account
    year: int
    season: MembershipSeason
    choice: typing.Optional[SectionChoice] = None
    registered: Sections = field(default_factory=list)
    last_year: Sections = field(default_factory=list)

    @property
    def is_chosen(self) -> bool:
        return self.choice is not None

    @property
    def sections(self) -> Sections:
        """A registration that is already in ORIS cannot be taken back."""
        wanted = self.choice.sections if self.choice else self.last_year
        return [section for section in Section if section in wanted or section in self.registered]

    @property
    def missing(self) -> Sections:
        return [section for section in self.sections if section not in self.registered]

    @property
    def registered_text(self) -> str:
        return ', '.join(section.label for section in Section if section in self.registered)

    @property
    def is_unknown(self) -> bool:
        return not self.is_chosen and not self.sections and not self.account.is_member_without_registration

    @property
    def is_only_mtbo(self) -> bool:
        return self.sections == [Section.MTBO]

    @property
    def text(self) -> str:
        return ', '.join(section.label for section in self.sections)

    def get_extra_fee(self, section: Section) -> int:
        """Price of the section when it is not the one included in the membership."""
        age = self.account.get_age_in(self.year)
        if age <= FREE_UP_TO_AGE:
            return 0
        if age <= YOUTH_FEE_UP_TO_AGE:
            return self.season.extra_section_fee_youth
        if section in (Section.OB, Section.MTBO):
            return self.season.extra_section_fee_ob_mtbo
        return self.season.extra_section_fee_other

    @property
    def extra_fee(self) -> int:
        """The first section, usually OB, is included in the membership."""
        return sum(self.get_extra_fee(section) for section in self.sections[1:])


def get_plans(accounts: typing.Iterable[Account], year: int) -> typing.Tuple[typing.List[SectionPlan], bool]:
    """The second value tells whether ORIS answered. Without it only the choices of the members are known."""
    accounts = list(accounts)
    registrations = load_registrations(year)
    registered, last_year = registrations or ({}, {})

    season = MembershipSeason.for_year(year)
    choices = {choice.account_id: choice for choice in SectionChoice.objects.filter(year=year, account__in=accounts)}
    plans = [
        SectionPlan(
            account=account, year=year, season=season, choice=choices.get(account.pk),
            registered=registered.get(account.oris_id, []), last_year=last_year.get(account.oris_id, []),
        ) for account in accounts
    ]
    return plans, registrations is not None


@dataclass
class Overview:
    year: int
    to_register: typing.List[typing.Tuple[Section, typing.List[SectionPlan]]]
    unpaid: typing.List[SectionPlan]
    unknown: typing.List[SectionPlan]
    only_mtbo: typing.List[SectionPlan]


def get_overview(year: int) -> typing.Optional[Overview]:
    """None when ORIS does not answer, everybody would look unregistered."""
    plans, available = get_plans(Account.objects.order_by('last_name', 'first_name'), year)
    if not available:
        return None
    paid = set(Transaction.objects.filter(
        purpose=Transaction.TransactionPurpose.CLUB_MEMBERSHIP, period__date_from__year=year,
    ).values_list('account_id', flat=True))

    ready = [plan for plan in plans if plan.account.pk in paid]
    return Overview(
        year=year,
        to_register=[(section, [plan for plan in ready if section in plan.missing]) for section in Section],
        unpaid=[plan for plan in plans if plan.account.pk not in paid and plan.missing],
        unknown=[plan for plan in plans if plan.is_unknown],
        only_mtbo=[plan for plan in plans if plan.is_only_mtbo],
    )
