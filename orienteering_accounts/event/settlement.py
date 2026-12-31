"""
Settlement of a race: what everybody cost and who pays it, the member or the club.

The rules are those of the page Spoluúčast on the club website. Amounts are whole Czech crowns,
those in the currency of a foreign race are converted by its exchange rate.
"""
import logging
import re
import typing
from dataclasses import dataclass, field
from decimal import Decimal

import requests
from django.conf import settings
from django.db import transaction as db_transaction
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.translation import gettext as _

from orienteering_accounts.account.models import Transaction, YearEndRanking
from orienteering_accounts.entry.models import Entry, EntryCost
from orienteering_accounts.event.models import Event, SharedCost
from orienteering_accounts.oris import choices as oris_choices
from orienteering_accounts.oris.client import ORISClient, ORISRateLimitExceeded

logger = logging.getLogger(__name__)

ZERO = Decimal(0)

ENTRY_FEE_KEY = 'fee'
LATE_FEE_KEY = 'late'


@dataclass
class Item:
    key: str
    kind: str
    name: str
    price: Decimal
    rule: Decimal  # what the club pays according to the rules or to the setting of the shared cost
    reason: str
    club: Decimal = ZERO
    is_manual: bool = False
    shared_cost: typing.Optional[SharedCost] = None
    original_price: typing.Optional[Decimal] = None  # in the currency of the race

    @property
    def member(self) -> Decimal:
        return self.price - self.club

    @property
    def is_editable(self) -> bool:
        return self.kind != EntryCost.Kind.FOOD


@dataclass
class Person:
    entry: Entry
    items: typing.List[Item] = field(default_factory=list)
    did_not_start: bool = False
    is_no_show_tolerated: bool = False
    note: str = ''

    def _sum(self, attribute: str, kind: str = None) -> Decimal:
        return sum((getattr(item, attribute) for item in self.items if kind in (None, item.kind)), ZERO)

    @property
    def price(self) -> Decimal:
        return self._sum('price')

    @property
    def club(self) -> Decimal:
        return self._sum('club')

    @property
    def member(self) -> Decimal:
        return self._sum('member')

    @property
    def prices_by_kind(self) -> typing.List[Decimal]:
        return [self._sum('price', kind) for kind in EntryCost.Kind.values]


def split_equally(total: int, count: int) -> typing.List[Decimal]:
    """Whole crowns that add up to the total, the first ones pay the rest."""
    base, rest = divmod(total, count)
    return [Decimal(base + (1 if i < rest else 0)) for i in range(count)]


class Settlement:
    """
    ``shared_costs`` are (key, cost, entry ids), the costs do not have to be saved yet.
    ``overrides`` are the contributions of the club changed by the leader, by (entry id, key of the item).
    """

    def __init__(
        self,
        event: Event,
        shared_costs: typing.Iterable[typing.Tuple[str, SharedCost, typing.Collection[int]]] = (),
        overrides: typing.Dict[typing.Tuple[int, str], Decimal] = None,
        notes: typing.Dict[int, str] = None,
    ):
        self.event = event
        self.overrides = overrides or {}
        self.notes = notes or {}
        self.oris_total_others = ZERO  # of the races that ORIS bills together with this one
        self.people = [
            self._get_person(entry)
            for entry in event.entries.select_related('account').order_by('account__last_name', 'account__first_name', 'pk')
        ]
        for key, cost, entry_ids in shared_costs:
            self._add_shared_cost(key, cost, entry_ids)
        for person in self.people:
            for item in person.items:
                override = self.overrides.get((person.entry.pk, item.key)) if item.is_editable else None
                item.is_manual = override is not None
                item.club = min(max(override, ZERO), item.price) if item.is_manual else item.rule

    @property
    def all_overrides(self) -> typing.List[typing.Tuple[int, str, Decimal]]:
        return [(*override, amount) for override, amount in self.overrides.items()]

    @property
    def waiting_overrides(self) -> typing.List[typing.Tuple[int, str, Decimal]]:
        """Changed amounts of costs that cannot be counted now, e.g. while the leader is retyping the total."""
        counted = {(person.entry.pk, item.key) for person in self.people for item in person.items}
        return [override for override in self.all_overrides if override[:2] not in counted]

    # ---------- What it cost ----------

    def _get_person(self, entry: Entry) -> Person:
        entry.event = self.event  # its results are asked for only once
        person = Person(entry)

        if not entry.services_only:
            share, reason, person.is_no_show_tolerated = entry.get_entry_fee_rule(check_started=True)
            person.did_not_start = (
                not (self.event.is_multi_stage or self.event.is_stage or self.event.is_training)
                and self.event.did_not_start(entry.account.registration_number)
            )
            base, surcharge = entry.split_fee()
            price = self.event.to_czk(base)
            person.items.append(Item(
                key=ENTRY_FEE_KEY, kind=EntryCost.Kind.ENTRY_FEE, name=_('Startovné'), price=price,
                rule=price - self.event.to_czk(base * share), reason=reason, original_price=base,
            ))
            if surcharge:
                price = self.event.to_czk(surcharge)
                person.items.append(Item(
                    key=LATE_FEE_KEY, kind=EntryCost.Kind.ENTRY_FEE, name=_('Pozdní přihláška'), price=price,
                    rule=price if self.event.is_relay else ZERO,
                    reason=_('Štafety hradí klub všem.') if self.event.is_relay else _('Navýšení platí každý sám.'),
                    original_price=surcharge,
                ))

        for service_id, service in Entry.aggregate_additional_services_by_id(entry.additional_services).items():
            person.items.append(Item(
                key=f'service-{service_id}', kind=EntryCost.Kind.OTHER, name=service['name'],
                price=self.event.to_czk(service['total_fee']), rule=ZERO, reason=_('Služby z ORISu si platí každý sám.'),
                original_price=service['total_fee'],
            ))

        if entry.pk in self.notes:
            person.note = self.notes[entry.pk]
        elif entry.debt_note:
            person.note = entry.debt_note
        elif person.did_not_start:
            person.note = _('Neúčast na závodě.')
        return person

    def _add_shared_cost(self, key: str, cost: SharedCost, entry_ids: typing.Collection[int]):
        people = [person for person in self.people if person.entry.pk in entry_ids]
        if not people:
            return
        for person, price in zip(people, split_equally(cost.total_czk, len(people))):
            rule, reason = self._get_club_contribution(person.entry, cost, price)
            person.items.append(Item(
                key=key, kind=cost.kind, name=str(cost), price=price, rule=min(rule, price), reason=reason, shared_cost=cost,
            ))

    # ---------- What the club pays ----------

    def _get_club_contribution(self, entry: Entry, cost: SharedCost, price: Decimal) -> typing.Tuple[Decimal, str]:
        if cost.kind == SharedCost.Kind.FOOD:
            return ZERO, _('Stravu si platí každý sám.')
        if cost.contribution != SharedCost.Contribution.RULES:
            amount = {
                SharedCost.Contribution.ALL: price,
                SharedCost.Contribution.NONE: ZERO,
                SharedCost.Contribution.FIXED: Decimal(cost.fixed_amount or 0),
            }[cost.contribution]
            return amount, _('Nastaveno u společného nákladu.')
        if cost.kind == SharedCost.Kind.TRANSPORT:
            return self._get_transport_contribution(entry, price)
        if cost.kind == SharedCost.Kind.ACCOMMODATION:
            return self._get_accommodation_contribution(entry, cost)
        return ZERO, _('Jiné náklady si platí každý sám.')

    def _get_transport_contribution(self, entry: Entry, price: Decimal) -> typing.Tuple[Decimal, str]:
        if entry.account.is_inactive_in(self.event.date.year):
            return ZERO, _('Neaktivní členové si dopravu platí sami.')
        if self.event.kind in (Event.Kind.UNOFFICIAL, Event.Kind.MULTI_STAGE) or self.event.is_training:
            return ZERO, _('Na tento druh akce si dopravu platí každý sám.')
        return price, _('Dopravu na závody hradí klub.')

    def _get_accommodation_contribution(self, entry: Entry, cost: SharedCost) -> typing.Tuple[Decimal, str]:
        event, account, year = self.event, entry.account, self.event.date.year

        def per_night(amount: int, reason: str) -> typing.Tuple[Decimal, str]:
            return Decimal(amount * cost.nights), reason

        if account.is_inactive_in(year) or account.is_small_child_in(year):
            return ZERO, _('Neaktivní členové a Skobičky si ubytování platí sami.')
        if not cost.is_in_beds:
            return ZERO, _('Klub přispívá jen na společné ubytování na postelích.')

        if event.is_mtbo:
            if event.kind == Event.Kind.CHAMPIONSHIP and self.licences.get(account.registration_number) == 'E':
                if event.is_relay:
                    return per_night(300, _('MČR štafet MTBO, licence E: 300 Kč za noc.'))
                return per_night(400, _('MČR MTBO, licence E: 400 Kč za noc.'))
            return ZERO, _('V MTBO klub přispívá jen licenci E na MČR.')

        if event.is_foot_orienteering and event.kind == Event.Kind.CHAMPIONSHIP:
            discipline = (event.discipline or {}).get('oris_id')
            if discipline not in settings.ORIS_CHAMPIONSHIP_DISCIPLINES_WITH_ACCOMMODATION:
                return ZERO, _('Na toto MČR klub na ubytování nepřispívá.')
            category_age = re.search(r'\d+', entry.category_name)
            if category_age and 16 <= int(category_age.group()) <= 21:
                return per_night(400, _('MČR, kategorie 16 až 21: do 400 Kč za noc.'))
            return ZERO, _('Na MČR klub přispívá jen kategoriím 16 až 21.')

        if event.is_foot_orienteering and event.kind == Event.Kind.A:
            licence = self.licences.get(account.registration_number, '')
            if licence in ('E', 'A', 'R'):
                return per_night(300, _('Licence %(licence)s: 300 Kč za noc.') % {'licence': licence})
            if licence != 'B':
                return ZERO, _('Klub přispívá jen licencím E, A, R a B.')
            position = self.ranking_positions.get(account.pk)
            if position is None:
                return ZERO, _('Licence B, ale v rankingu k 31. 12. %(year)s není.') % {'year': year - 1}
            if position <= 100:
                return per_night(200, _('Licence B, %(position)s. v rankingu: 200 Kč za noc.') % {'position': position})
            return ZERO, _('Licence B, ale v rankingu až %(position)s.') % {'position': position}

        return ZERO, _('Na tomto druhu závodu klub na ubytování nepřispívá.')

    @cached_property
    def licences(self) -> typing.Dict[str, str]:
        """Account.licence may come from another sport, so ORIS is asked for the sport of the race."""
        sport = oris_choices.SPORT_MTBO if self.event.is_mtbo else oris_choices.SPORT_OB
        try:
            users = ORISClient.get_registered_users(year=self.event.date.year, sport=sport, club_id=settings.CLUB_ID)
        except (requests.RequestException, ORISRateLimitExceeded):
            logger.warning(f'Failed to fetch licences for event {self.event}', exc_info=True)
            users = []
        if users:
            return {user.registration_number: user.licence for user in users}
        return {person.entry.account.registration_number: person.entry.account.licence for person in self.people}

    @cached_property
    def ranking_positions(self) -> typing.Dict[int, int]:
        return dict(
            YearEndRanking.objects.filter(year=self.event.date.year - 1).values_list('account_id', 'position')
        )

    # ---------- Totals ----------

    @property
    def price(self) -> Decimal:
        return sum((person.price for person in self.people), ZERO)

    @property
    def club(self) -> Decimal:
        return sum((person.club for person in self.people), ZERO)

    @property
    def member(self) -> Decimal:
        return sum((person.member for person in self.people), ZERO)

    @property
    def prices_by_kind(self) -> typing.List[Decimal]:
        return [sum(prices, ZERO) for prices in zip(*(person.prices_by_kind for person in self.people))]

    @property
    def oris_total(self) -> Decimal:
        """Entry fees and services in the currency of the race, to compare with ORIS."""
        return sum((person.entry.fee + person.entry.additional_services_cost_sum for person in self.people), self.oris_total_others)

    @property
    def oris_total_czk(self) -> Decimal:
        return self.event.to_czk(self.oris_total)

    @property
    def shared_cost_summaries(self) -> typing.Dict[str, dict]:
        summaries = {}
        for person in self.people:
            for item in person.items:
                if not item.shared_cost:
                    continue
                summary = summaries.setdefault(item.key, {'cost': item.shared_cost, 'prices': [], 'club': ZERO, 'member': ZERO})
                summary['prices'].append(item.price)
                summary['club'] += item.club
                summary['member'] += item.member
        return {
            key: {
                'from': int(min(summary['prices'])), 'to': int(max(summary['prices'])),
                'club': int(summary['club']), 'member': int(summary['member']),
                # Converted from the currency of the race, the leader wants to see to what
                **({'total': summary['cost'].total_czk} if summary['cost'].is_in_event_currency else {}),
            }
            for key, summary in summaries.items()
        }

    # ---------- Saving ----------

    @db_transaction.atomic
    def save(self, close: bool):
        """A draft is kept only for the leader. Closing charges the members, repeated closing corrects the amounts."""
        EntryCost.objects.filter(entry__event=self.event).delete()
        EntryCost.objects.bulk_create([
            EntryCost(
                entry=person.entry, shared_cost=item.shared_cost, key='' if item.shared_cost else item.key, kind=item.kind,
                name=item.name[:255], price=item.price, club_amount=item.club, is_manual=item.is_manual,
            )
            for person in self.people for item in person.items
        ])

        for person in self.people:
            person.entry.debt_note = person.note
            person.entry.save(update_fields=['debt_note'])

        if not close:
            return

        for person in self.people:
            self._charge(person)

        self.event.bills_solved = True
        self.event.processing_state = Event.ProcessingType.BILLS_SOLVED
        self.event.bills_solved_at = timezone.now()
        self.event.save(update_fields=['processing_state', 'bills_solved', 'bills_solved_at'])

    def _charge(self, person: Person):
        entry = person.entry
        leader_name = self.event.leader.full_name if self.event.leader else ''
        entry_fee = sum((i.member for i in person.items if i.kind == EntryCost.Kind.ENTRY_FEE), ZERO)
        services = sum((i.member for i in person.items if i.key.startswith('service-')), ZERO)

        # Reading of the older columns must still make sense, they are in the currency of the race
        entry.debt = ((entry_fee + services) / self.event.exchange_rate).quantize(Decimal('0.01'))
        entry.other_debt = (
            (person.member - entry_fee - services) / self.event.exchange_rate
        ).quantize(Decimal('0.01'))
        entry.no_show_tolerated = person.is_no_show_tolerated and any(
            item.key == ENTRY_FEE_KEY and item.club for item in person.items
        )
        entry.save(update_fields=['debt', 'other_debt', 'no_show_tolerated'])

        entry.transactions.update_or_create(
            purpose=Transaction.TransactionPurpose.ENTRY,
            account=entry.account,
            defaults=dict(amount=-entry_fee, is_future=False, author_name=leader_name, note=person.note),
        )

        # The transactions are reused, so that they keep the date when the member learned about them
        unused = list(entry.transactions.filter(
            purpose=Transaction.TransactionPurpose.ENTRY_OTHER, account=entry.account
        ).order_by('pk'))
        for item in person.items:
            if item.kind == EntryCost.Kind.ENTRY_FEE or not item.member:
                continue
            charge = next((t for t in unused if t.note == item.name), None)
            if charge:
                unused.remove(charge)
            else:
                charge = Transaction(
                    origin_entry=entry, account=entry.account, purpose=Transaction.TransactionPurpose.ENTRY_OTHER, note=item.name
                )
            charge.amount = -item.member
            charge.is_future = False
            charge.author_name = leader_name if item.shared_cost else 'System'
            charge.save()
        for charge in unused:
            charge.delete()
