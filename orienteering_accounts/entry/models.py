import logging
import typing
from datetime import datetime
from decimal import Decimal
from encodings import search_function

from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from orienteering_accounts.account.models import Account, Transaction
from orienteering_accounts.oris.models import BaseEntry

logger = logging.getLogger(__name__)

# Children up to this age may miss two races a year, the club pays the entry fee
NO_SHOWS_TOLERATED_MAX_AGE = 14
NO_SHOWS_TOLERATED_PER_YEAR = 2
NO_SHOWS_TOLERATED_FROM_YEAR = 2027


class Entry(models.Model):
    oris_id = models.PositiveIntegerField(unique=True, null=True)
    oris_category_id = models.PositiveIntegerField()
    category_name = models.CharField(max_length=255, blank=True, default='')
    account = models.ForeignKey('account.Account', related_name='entries', on_delete=models.CASCADE)
    event = models.ForeignKey('event.Event', related_name='entries', on_delete=models.CASCADE)
    fee = models.PositiveIntegerField(default=0)
    oris_created = models.DateTimeField(null=True, blank=True)
    oris_updated = models.DateTimeField(null=True, blank=True)
    rent_si = models.BooleanField(default=False)
    additional_services = models.JSONField(default={})
    debt = models.DecimalField(decimal_places=2, max_digits=9, null=True, validators=(MinValueValidator(0),))
    other_debt = models.DecimalField(decimal_places=2, max_digits=9, null=True, validators=(MinValueValidator(0),))
    debt_note = models.CharField(max_length=255, null=True, blank=True)
    oris_club_note = models.TextField(blank=True, null=True)
    services_only = models.BooleanField(default=False)
    no_show_tolerated = models.BooleanField(default=False)

    def __str__(self):
        return f'{self.event} entry {self.account}'

    @staticmethod
    def aggregate_additional_services_by_id(services: list) -> typing.Dict[int, dict]:
        aggregated = {}
        for service in services or []:
            service_id = service['Service']['ID']
            aggregated_service = aggregated.setdefault(
                service_id, {'name': service['Service']['NameCZ'], 'total_fee': Decimal(0)}
            )
            aggregated_service['total_fee'] += Decimal(service['TotalFee'])
        return aggregated

    @classmethod
    def upsert_from_oris(cls, entry: BaseEntry, event: 'Event', additional_services: list = None) -> typing.Optional['Entry']:
        if not entry.is_valid:
            return

        try:
            account = Account.objects.get(**entry.account_kwargs)
        except Account.DoesNotExist:
            logger.warning(f'Entry for event {event} not created, account ORIS ID {entry.account_kwargs} does not exists.')
            return

        return cls._upsert(
            account, event, additional_services,
            entry_fields=entry.dict(exclude={'oris_user_id', 'registration_number'}),
            services_only=False,
        )

    @classmethod
    def upsert_services_only_from_oris(cls, oris_user_id: int, event: 'Event', additional_services: list) -> typing.Optional['Entry']:
        try:
            account = Account.objects.get(oris_id=oris_user_id)
        except Account.DoesNotExist:
            logger.warning(f'Services-only entry for event {event} not created, account ORIS ID {oris_user_id} does not exists.')
            return

        return cls._upsert(
            account, event, additional_services,
            entry_fields={
                'oris_id': None,
                'oris_category_id': 0,
                'category_name': '',
                'fee': 0,
                'oris_created': timezone.now(),
                'oris_updated': None,
                'rent_si': False,
                'oris_club_note': '',
            },
            services_only=True,
        )

    @classmethod
    def _upsert(cls, account: Account, event: 'Event', additional_services: list, entry_fields: dict, services_only: bool) -> 'Entry':
        existing = cls.objects.filter(account_id=account.pk, event_id=event.pk).first()
        old_services_raw = existing.additional_services if existing else None
        old_services = old_services_raw if isinstance(old_services_raw, list) else []

        instance, created = cls.objects.update_or_create(
            account_id=account.pk,
            event_id=event.pk,
            defaults={
                'additional_services': additional_services,
                'services_only': services_only,
                **entry_fields
            }
        )

        entry_amount = -event.to_czk(instance.fee_after_club_discount_future)
        if created:
            instance.transactions.create(
                account=account,
                amount=entry_amount,
                purpose=Transaction.TransactionPurpose.ENTRY,
                author_name="System",
                is_future=True
            )
        else:
            # The race entry may have been added, cancelled or changed since the last sync
            entry_transaction = instance.transactions.filter(
                purpose=Transaction.TransactionPurpose.ENTRY,
                is_future=True,
                author_name="System",
            ).order_by('id').first()
            if entry_transaction and entry_transaction.amount != entry_amount:
                entry_transaction.amount = entry_amount
                entry_transaction.save(update_fields=['amount'])

        new_services = additional_services or []
        old_by_id = cls.aggregate_additional_services_by_id(old_services)
        new_by_id = cls.aggregate_additional_services_by_id(new_services)

        for service_id, old_service in old_by_id.items():
            if service_id not in new_by_id:
                instance.transactions.filter(
                    purpose=Transaction.TransactionPurpose.ENTRY_OTHER,
                    is_future=True,
                    author_name="System",
                    note=old_service['name'],
                ).delete()

        for service_id, new_service in new_by_id.items():
            old_service = old_by_id.get(service_id)
            if old_service is None:
                instance.transactions.create(
                    account=account,
                    amount=-event.to_czk(new_service['total_fee']),
                    purpose=Transaction.TransactionPurpose.ENTRY_OTHER,
                    author_name="System",
                    note=new_service['name'],
                    is_future=True
                )
            elif old_service['total_fee'] != new_service['total_fee']:
                existing = instance.transactions.filter(
                    purpose=Transaction.TransactionPurpose.ENTRY_OTHER,
                    is_future=True,
                    author_name="System",
                    note=new_service['name'],
                ).order_by('id').first()
                if existing:
                    existing.amount = -event.to_czk(new_service['total_fee'])
                    existing.save(update_fields=['amount'])

        return instance

    def split_fee(self) -> typing.Tuple[Decimal, Decimal]:
        """Entry fee of the category and the surcharge for a late entry."""
        fee = Decimal(self.fee)
        category_fee = self.event.get_category_fee(self.category_name)
        base = min(category_fee, fee) if category_fee else fee
        return base, fee - base

    @property
    def tolerated_no_shows(self) -> int:
        """How many times the club has already paid for a race that the member missed this year."""
        return Entry.objects.filter(
            account=self.account, no_show_tolerated=True, event__bills_solved=True, event__date__year=self.event.date.year
        ).exclude(event=self.event).count()

    def get_entry_fee_rule(self, check_started: bool = False) -> typing.Tuple[Decimal, str, bool]:
        """What part of the entry fee the member pays (0 to 1), why, and whether it is a tolerated absence."""
        event, account, year = self.event, self.account, self.event.date.year  # races are often billed after New Year

        if event.is_relay:
            return Decimal(0), _('Štafety hradí klub všem.'), False
        if event.is_own_race:
            return Decimal(0), _('Závod pořádá náš klub.'), False
        if event.kind in (event.Kind.UNOFFICIAL, event.Kind.MULTI_STAGE):
            return Decimal(1), _('Na tomto druhu závodu platí startovné každý sám.'), False
        if account.is_small_child_in(year):
            return Decimal(1), _('Skobičky platí celé startovné.'), False
        if account.is_inactive_in(year):
            return Decimal(1), _('Neaktivní členové platí celé startovné.'), False
        if check_started and event.did_not_start(account.registration_number):
            if year < NO_SHOWS_TOLERATED_FROM_YEAR or account.get_age_in(year) > NO_SHOWS_TOLERATED_MAX_AGE:
                return Decimal(1), _('Neúčast na závodě platí každý celou.'), False
            earlier = self.tolerated_no_shows
            if earlier >= NO_SHOWS_TOLERATED_PER_YEAR:
                return Decimal(1), _('Klub promíjí jen dvě neúčasti za rok.'), False
            return Decimal(0), _('%(number)s. prominutá neúčast ze dvou za rok.') % {'number': earlier + 1}, True
        if account.is_adult_in(year):
            return Decimal('0.5'), _('Aktivní dospělí platí půlku.'), False
        return Decimal(0), _('Dětem a mládeži hradí startovné klub.'), False

    def get_feed_after_club_discount(self, check_started: bool = False) -> Decimal:
        share, _reason, _tolerated = self.get_entry_fee_rule(check_started)
        base, surcharge = self.split_fee()
        # Everybody pays the surcharge for a late entry, relays are entered by the club
        return base * share + (Decimal(0) if self.event.is_relay else surcharge)

    @property
    def fee_after_club_discount(self) -> Decimal:
        return self.get_feed_after_club_discount(check_started=True)

    @property
    def fee_after_club_discount_future(self):
        return self.get_feed_after_club_discount(check_started=False)

    @property
    def additional_services_cost_sum(self) -> Decimal:
        additional_services_cost_sum = Decimal(0)

        self.additional_services: list

        if self.additional_services:
            for service in self.additional_services:
                additional_services_cost_sum += Decimal(service['TotalFee'])

        return additional_services_cost_sum

    @property
    def debt_init(self):
        return self.fee_after_club_discount + self.additional_services_cost_sum


class EntryCost(models.Model):
    """
    One line of the settlement of a race: what it cost and how much of it the club paid.

    The member's part is also in the transactions, the club's part is recorded only here.
    Lines of races whose bills are not solved yet are only a draft of the leader.
    """

    class Kind(models.TextChoices):
        ENTRY_FEE = 'ENTRY_FEE', gettext_lazy('Startovné')
        TRANSPORT = 'TRANSPORT', gettext_lazy('Doprava')
        ACCOMMODATION = 'ACCOMMODATION', gettext_lazy('Ubytování')
        FOOD = 'FOOD', gettext_lazy('Strava')
        OTHER = 'OTHER', gettext_lazy('Jiné')

    entry = models.ForeignKey('entry.Entry', on_delete=models.CASCADE, related_name='costs')
    shared_cost = models.ForeignKey('event.SharedCost', on_delete=models.CASCADE, null=True, related_name='entry_costs')
    key = models.CharField(max_length=50)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    name = models.CharField(max_length=255)
    price = models.DecimalField(decimal_places=2, max_digits=9)
    club_amount = models.DecimalField(decimal_places=2, max_digits=9)
    is_manual = models.BooleanField(default=False)

    class Meta:
        ordering = ('pk',)

    def __str__(self):
        return f'{self.entry} {self.name}'

    @property
    def member_amount(self) -> Decimal:
        return self.price - self.club_amount
