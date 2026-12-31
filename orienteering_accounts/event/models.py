import typing, logging
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import urljoin

import requests
from django.conf import settings
from django.core.cache import cache
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.db.models import Q, QuerySet
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.translation import ugettext_lazy as _

from orienteering_accounts.account.models import Account, Transaction
from orienteering_accounts.core.models import BaseModel
from orienteering_accounts.entry.models import Entry
from orienteering_accounts.oris.client import ORISClient, ORISRateLimitExceeded
from orienteering_accounts.core.utils import emails as email_utils
from orienteering_accounts.oris import choices as oris_choices
from orienteering_accounts.oris.exchange_rates import get_exchange_rate_to_czk
from orienteering_accounts.oris.models import Event as OrisEvent, Result

logger = logging.getLogger(__name__)


class Event(models.Model):

    class ProcessingType(models.TextChoices):
        UNPROCESSED = 'UNPROCESSED', _('Nezpracován')
        PAYMENT_INFO_EMAIL_SENT = 'PAYMENT_INFO_EMAIL_SENT', _('Odeslán příkaz k platbě')
        LEADER_EMAIL_SENT = 'LEADER_EMAIL_SENT', _('Odeslán email vedoucímu')
        BILLS_EMAIL_SENT = 'BILLS_EMAIL_SENT', _('Odeslány dluhy vedoucímu')
        BILLS_SOLVED = 'BILLS_SOLVED', _('Dluhy spočteny')

    class Kind(models.TextChoices):
        CHAMPIONSHIP = 'CHAMPIONSHIP', _('MČR')
        A = 'A', _('Žebříček A nebo Český pohár')
        B = 'B', _('Žebříček B, oblastní a další oficiální')
        UNOFFICIAL = 'UNOFFICIAL', _('Zimní liga a jiný neoficiální závod')
        MULTI_STAGE = 'MULTI_STAGE', _('Letní vícedenní')

    oris_id = models.PositiveIntegerField(unique=True)
    name = models.CharField(max_length=255, verbose_name=_('Název'))
    date = models.DateField()
    organizer_1 = models.JSONField()
    organizer_2 = models.JSONField(default=dict)
    region = models.CharField(max_length=50)
    sport = models.JSONField(null=True, blank=True)
    discipline = models.JSONField()
    level = models.JSONField()
    ranking = models.DecimalField(decimal_places=2, max_digits=3, default=Decimal('0.0'))
    si_type = models.JSONField(default=dict)
    cancelled = models.BooleanField(default=False)
    gps_lat = models.CharField(max_length=50)
    gps_lon = models.CharField(max_length=50)
    venue = models.CharField(max_length=255, verbose_name=_('Místo'))
    oris_version = models.PositiveSmallIntegerField(null=True, blank=True)
    oris_classes_last_modified_timestamp = models.PositiveIntegerField(null=True, blank=True)
    oris_services_last_modified_timestamp = models.PositiveIntegerField(null=True, blank=True)
    oris_club_entry_count = models.PositiveIntegerField(default=0)
    oris_club_entry_last_modified_timestamp = models.PositiveIntegerField(null=True, blank=True)
    oris_club_service_entry_count = models.PositiveIntegerField(default=0)
    oris_club_service_entry_last_modified_timestamp = models.PositiveIntegerField(null=True, blank=True)
    oris_parent_id = models.PositiveIntegerField(null=True, blank=True)
    # Races of one weekend that ORIS bills together, every one of them then has the same balance
    oris_multi_parent_id = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=255, blank=True, default='')
    ob_postupy = models.CharField(max_length=255, blank=True, null=True)
    categories_data = models.JSONField(default=dict)
    entry_date_1 = models.DateTimeField(blank=True, null=True)
    entry_date_2 = models.DateTimeField(blank=True, null=True)
    entry_date_3 = models.DateTimeField(blank=True, null=True)
    entry_bank_account = models.CharField(max_length=255, blank=True, default='')
    links = models.JSONField(default=dict)
    additional_services = models.JSONField(default=dict)
    currency = models.CharField(max_length=3, default='CZK')
    exchange_rate = models.DecimalField(decimal_places=6, max_digits=12, default=Decimal('1'), verbose_name=_('Kurz'))
    # Set by the leader according to the bank, the import must not change it
    is_exchange_rate_manual = models.BooleanField(default=False)
    bills_solved = models.BooleanField(default=False)

    ### Internals
    handled = models.BooleanField(default=False)
    handled_disabled = models.BooleanField(default=False)
    leader = models.ForeignKey(Account, on_delete=models.SET_NULL, blank=True, null=True)
    processing_state = models.CharField(max_length=50, choices=ProcessingType.choices, default=ProcessingType.UNPROCESSED)
    kind_override = models.CharField(max_length=20, choices=Kind.choices, blank=True, default='', verbose_name=_('Druh závodu'))
    bills_solved_at = models.DateTimeField(null=True, blank=True)
    entries_synced_at = models.DateTimeField(null=True, blank=True)

    # Balance of the club from ORIS, in the currency of the race
    balance_total = models.DecimalField(decimal_places=2, max_digits=9, null=True, blank=True)
    balance_paid = models.DecimalField(decimal_places=2, max_digits=9, null=True, blank=True)
    balance_vs = models.CharField(max_length=50, blank=True, default='')
    balance_synced_at = models.DateTimeField(null=True, blank=True)

    # E-mail with the payment for the administrators, they check it and send it to the treasurer
    payment_review_sent_at = models.DateTimeField(null=True, blank=True)
    payment_review_reminded_at = models.DateTimeField(null=True, blank=True)
    # Nothing was owed at the deadline of the entries, the e-mail is sent if it changes
    is_payment_review_waiting = models.BooleanField(default=False)

    class Meta:
        ordering = ("date",)

    def __str__(self):
        return f'{self.name} {self.date}'

    @property
    def is_in_foreign_currency(self) -> bool:
        return bool(self.currency) and self.currency != 'CZK'

    @property
    def is_exchange_rate_missing(self) -> bool:
        """The default rate stays there until the first successful download."""
        return self.is_in_foreign_currency and self.exchange_rate == 1

    def to_czk(self, amount: Decimal) -> Decimal:
        return (amount * self.exchange_rate).quantize(Decimal('1'))

    @property
    def billed_together_id(self) -> int:
        return self.oris_multi_parent_id or self.oris_id

    @property
    def billed_together(self) -> models.QuerySet:
        """This race and the others that ORIS bills with it."""
        return Event.objects.filter(Q(oris_id=self.billed_together_id) | Q(oris_multi_parent_id=self.billed_together_id))

    @property
    def oris_url(self):
        return "https://oris.ceskyorientak.cz/Zavod?id=" + str(self.oris_id)

    @property
    def organizers(self):
        str = f"{self.organizer_1['name']}"
        if self.organizer_2:
            str += f", {self.organizer_2['Name']}"
        return str

    @classmethod
    def import_from_oris(cls):
        today = timezone.localdate()
        date_from = today - timedelta(days=settings.REFRESH_EVENTS_BEFORE_DAYS)
        date_to = today + timedelta(days=settings.ORIS_EVENT_LIST_WINDOW_DAYS_AHEAD)

        for sport in [oris_choices.SPORT_OB, oris_choices.SPORT_MTBO, oris_choices.SPORT_LOB]:
            for event in ORISClient.get_events(
                sport=sport,
                include_unofficial_events=1,
                date_from=date_from,
                date_to=date_to,
                my_club_id=settings.CLUB_ID or None,
            ):
                cls._sync_from_oris_list_item(event, today)

    @classmethod
    # 'date' is quoted: Event.date above is a model field, so an unquoted
    # annotation would silently bind to it instead of the datetime.date type.
    def _sync_from_oris_list_item(cls, event: OrisEvent, today: 'date') -> None:
        with transaction.atomic():
            existing = cls.objects.filter(oris_id=event.oris_id).first()

            # Compare before writing: the upsert below overwrites the very
            # markers we are comparing against.
            detail_changed = existing is None or (
                existing.oris_version != event.oris_version
                or existing.oris_classes_last_modified_timestamp != event.oris_classes_last_modified_timestamp
                or existing.oris_services_last_modified_timestamp != event.oris_services_last_modified_timestamp
            )
            entries_changed = existing is None or (
                existing.oris_club_entry_count != event.oris_club_entry_count
                or existing.oris_club_entry_last_modified_timestamp != event.oris_club_entry_last_modified_timestamp
            )
            services_changed = existing is None or (
                existing.oris_club_service_entry_count != event.oris_club_service_entry_count
                or existing.oris_club_service_entry_last_modified_timestamp != event.oris_club_service_entry_last_modified_timestamp
            )

            instance = cls.upsert_from_oris(event)

            if detail_changed:
                instance._refresh_from_oris()

            if instance.cancelled:
                # Its estimated debts are removed by remove_payments_of_cancelled_events
                return

            if existing is not None and existing.cancelled:
                # The event takes place after all: start over, the estimated debts are created with the entries
                instance.entries.filter(transactions__isnull=True).delete()
                entries_changed = True

            if not instance.date or instance.date < today:
                # Past events are in the window only so their detail stays
                # fresh; re-syncing their entries could delete bill history.
                return

            instance._update_exchange_rate()

            if entries_changed or services_changed:
                instance.update_entries()

            if instance.should_be_handled():
                instance.handled = True
                instance.save(update_fields=['handled'])
                instance.assign_leader_by_rules()

    @classmethod
    def get_events_without_leader(cls):
        return cls.objects.filter(handled=True, cancelled=False, leader__isnull=True, date__gte=timezone.localdate())

    def assign_leader_by_rules(self) -> bool:
        if self.leader_id:
            return False

        rule = next((rule for rule in EventLeaderRule.objects.select_related('leader') if rule.matches(self)), None)
        if not rule or not rule.leader or not rule.leader.is_active:
            return False

        self.leader = rule.leader
        self.leader.ensure_leader_key()
        self.save(update_fields=['leader'])
        transaction.on_commit(self._notify_leader_assigned_by_rules)
        return True

    def _notify_leader_assigned_by_rules(self):
        try:
            self.send_leader_assigned_email()
        except Exception:
            # The import of the other events must go on, the leader gets the e-mail with entries later anyway
            logger.exception(f'Cannot notify the leader assigned to event {self}.')

    @classmethod
    def remove_payments_of_cancelled_events(cls):
        """Removes the estimated debts. Bills confirmed by the leader stay, the organizer may keep a part of the fee."""
        Transaction.objects.filter(origin_entry__event__cancelled=True, is_future=True).delete()

    @classmethod
    def upsert_from_oris(cls, event):
        instance, _ = cls.objects.update_or_create(
            oris_id=event.oris_id,
            defaults=event.dict(exclude_unset=True)
        )
        instance.refresh_from_db()
        return instance

    @classmethod
    def reconcile_entries_from_oris(cls):
        """Re-sync entries of handled upcoming events whose markers we may have missed.

        Change detection trusts timestamps ORIS sets for us; this is the
        backstop, gated on staleness so it runs at most once per
        ORIS_ENTRIES_RECONCILE_HOURS per event. Handled events sitting beyond
        the list window get their own detail refreshed here too, since this
        pass is the only thing that still touches them once
        ORIS_EVENT_LIST_WINDOW_DAYS_AHEAD stops covering them - so that
        refresh inherits the same staleness bound instead of firing on every
        five-minute run.
        """
        window_end = timezone.localdate() + timedelta(days=settings.ORIS_EVENT_LIST_WINDOW_DAYS_AHEAD)
        stale_before = timezone.now() - timedelta(hours=settings.ORIS_ENTRIES_RECONCILE_HOURS)

        events = cls.objects.filter(
            handled=True,
            cancelled=False,
            date__gte=timezone.localdate(),
        ).filter(
            Q(entries_synced_at__isnull=True) | Q(entries_synced_at__lt=stale_before)
        )

        for event in events:
            with transaction.atomic():
                event.update_entries()

            if event.date > window_end:
                # Beyond the list window this is the only thing that refreshes
                # the event's own fields, so it inherits the staleness bound
                # above rather than firing on every five-minute run.
                event._refresh_from_oris()

    def _refresh_from_oris(self):
        oris_event = ORISClient.get_event(self.oris_id)
        self.upsert_from_oris(oris_event)
        self.refresh_from_db()

    def _update_exchange_rate(self):
        if not self.is_in_foreign_currency or self.is_exchange_rate_manual:
            return
        try:
            self.exchange_rate = get_exchange_rate_to_czk(self.currency)
            self.save(update_fields=['exchange_rate'])
        except Exception:
            logger.warning(f'Failed to fetch exchange rate for event {self}', exc_info=True)

    @classmethod
    def send_payment_info_emails(cls):
        for event in cls.objects.filter(
            processing_state=cls.ProcessingType.UNPROCESSED,
            handled=True,
            cancelled=False,
            entry_date_1__lte=timezone.now()
        ):
            logger.info(f'Sending payment email for event {event}.')
            event.send_payment_info_email()

    def update_entries(self):
        additional_services = ORISClient.get_event_additional_services(self.oris_id)

        account_ids = set()
        claimed_user_ids = set()

        for entry in ORISClient.get_event_entries(self.oris_id):

            entry_additional_services = entry.get_additional_services(additional_services)
            claimed_user_ids.update(int(service['UserID']) for service in entry_additional_services)

            entry = Entry.upsert_from_oris(entry, self, entry_additional_services)
            if entry:
                account_ids.add(entry.account_id)

        for user_id in set(additional_services.keys()) - claimed_user_ids:
            entry = Entry.upsert_services_only_from_oris(user_id, self, additional_services[user_id])
            if entry:
                account_ids.add(entry.account_id)

        for entry in self.entries.exclude(account_id__in=account_ids):
            entry.transactions.filter(is_future=True).delete()
            entry.delete()

        self.entries_synced_at = timezone.now()
        self.save(update_fields=['entries_synced_at'])

    def send_payment_info_email(self):

        event_balance = ORISClient.get_club_event_balance(self.oris_id)

        if not event_balance:
            return

        self.store_balance(event_balance)
        self.is_payment_review_waiting = event_balance.to_be_paid <= 0
        # The races billed together have the same amount, one e-mail is enough until somebody solves it
        if not self.is_payment_review_waiting and not (settings.EVENT_PAYMENT_TREASURER_EMAILS and self.is_payment_review_pending):
            self.send_payment_review(event_balance.to_be_paid, event_balance.currency, event_balance.payment_vs)
            self.payment_review_sent_at = timezone.now()

        if self.processing_state == Event.ProcessingType.UNPROCESSED:
            self.processing_state = Event.ProcessingType.PAYMENT_INFO_EMAIL_SENT
        self.save(update_fields=['processing_state', 'is_payment_review_waiting', 'payment_review_sent_at'])

    def send_payment_review(self, amount: Decimal, currency: str, variable_symbol: typing.Optional[str], is_reminder: bool = False):
        context = {
            'event': self,
            'amount': amount,
            'currency': currency,
            'variable_symbol': variable_symbol,
            'club_id': settings.CLUB_ID,
            'is_reminder': is_reminder,
            'has_treasurer': bool(settings.EVENT_PAYMENT_TREASURER_EMAILS),
        }
        email_utils.send_email(
            recipient_list=settings.EVENT_PAYMENT_EMAILS_SEND_TO,
            subject=f'{self.date.strftime("%d.%m.%Y")} {self.oris_id} {self.name} - platba{" (připomínka)" if is_reminder else ""}',
            html_content=render_to_string('emails/event_payment_info.html', context)
        )

    @property
    def is_payment_review_pending(self) -> bool:
        """The administrators got the e-mail and have neither sent nor refused the payment yet."""
        reviewed = self.billed_together.aggregate(last=models.Max('payment_review_sent_at'))['last']
        return reviewed is not None and not self.payment_orders_together.filter(created__gte=reviewed).exists()

    @property
    def payment_orders_together(self) -> models.QuerySet:
        return EventPaymentOrder.objects.filter(event__in=self.billed_together).select_related('sent_by')

    def store_balance(self, balance):
        self.balance_total = balance.total if balance else Decimal(0)
        self.balance_paid = balance.paid if balance else Decimal(0)
        self.balance_vs = ((balance.payment_vs if balance else '') or '')[:50]
        self.balance_synced_at = timezone.now()
        self.save(update_fields=['balance_total', 'balance_paid', 'balance_vs', 'balance_synced_at'])

    @classmethod
    def send_leader_debts_emails(cls):
        for event in cls.objects.filter(
            processing_state=cls.ProcessingType.LEADER_EMAIL_SENT,
            leader__isnull=False,
            handled=True,
            cancelled=False,
            date__lt=timezone.localdate()
        ):
            logger.info(f'Sending debts email to leader for event {event}.')
            event.send_leader_debts_email()

    def send_leader_debts_email(self):

        assert self.processing_state == Event.ProcessingType.LEADER_EMAIL_SENT and self.leader

        context = {
            'event': self,
            'bills_url': f'https://{settings.PROJECT_DOMAIN}{reverse("events:bills", args=[self.pk, self.leader.leader_key])}'
        }

        html_content = render_to_string('emails/event_debts.html', context)

        email_utils.send_email(
            recipient_list=[self.leader.email],
            subject=f'{self.date.strftime("%d.%m.%Y")} {self.oris_id} {self.name} - dluhy',
            html_content=html_content
        )

        self.processing_state = Event.ProcessingType.BILLS_EMAIL_SENT
        self.save(update_fields=['processing_state'])

    @classmethod
    def send_leader_entries_emails(cls):
        for event in cls.objects.filter(
            processing_state=cls.ProcessingType.PAYMENT_INFO_EMAIL_SENT,
            leader__isnull=False,
            handled=True,
            cancelled=False,
            entry_date_1__lte=timezone.now(),
            entries__services_only=False
        ).distinct():
            logger.info(f'Sending entries email to leader for event {event}.')
            event.send_leader_entries_email()

    def send_leader_assigned_email(self):
        assert self.leader
        if not self.leader.email:
            logger.warning(f'Cannot notify newly assigned leader for event {self}: leader has no email.')
            return

        context = {
            'event': self,
            'entries_url': f'https://{settings.PROJECT_DOMAIN}{reverse("events:entries_preview", args=[self.pk, self.leader.leader_key])}'
        }

        html_content = render_to_string('emails/event_leader_assigned.html', context)

        email_utils.send_email(
            recipient_list=[self.leader.email],
            subject=f'{self.date.strftime("%d.%m.%Y")} {self.oris_id} {self.name} - jsi vedoucím závodu',
            html_content=html_content
        )

    def send_leader_entries_email(self):

        assert self.racing_entries.exists() and self.leader

        context = {
            'event': self,
            'entries_url': f'https://{settings.PROJECT_DOMAIN}{reverse("events:entries_preview", args=[self.pk, self.leader.leader_key])}'
        }

        html_content = render_to_string('emails/event_entries.html', context)

        email_utils.send_email(
            recipient_list=[self.leader.email],
            subject=f'{self.date.strftime("%d.%m.%Y")} {self.oris_id} {self.name} - přihlášky',
            html_content=html_content
        )

        self.processing_state = Event.ProcessingType.LEADER_EMAIL_SENT
        self.save(update_fields=['processing_state'])

    def get_category_fee(self, category_name: str) -> Decimal:
        for _, category_dict in self.categories_data.items():
            if category_dict.get('Name') == category_name:
                return Decimal(category_dict.get('Fee', 0))
        return Decimal(0)

    @property
    def is_multi_stage(self):
        return True if self.discipline and self.discipline.get('oris_id') == settings.ORIS_STAGE_RACE_ID else False

    @property
    def is_stage(self):
        return True if self.level and self.level.get('oris_id') == settings.ORIS_LEVEL_STAGE else False

    @property
    def is_without_club_contribution(self):
        return True if self.level and self.level.get('oris_id') in settings.ORIS_LEVELS_WITHOUT_CLUB_CONTRIBUTION else False

    @property
    def kind_from_oris(self) -> 'Event.Kind':
        level = (self.level or {}).get('oris_id')
        if self.is_multi_stage or level in settings.ORIS_LEVELS_MULTI_STAGE:
            return self.Kind.MULTI_STAGE
        if self.is_without_club_contribution:
            return self.Kind.UNOFFICIAL
        if level in settings.ORIS_LEVELS_CHAMPIONSHIP:
            return self.Kind.CHAMPIONSHIP
        if level in settings.ORIS_LEVELS_A:
            return self.Kind.A
        return self.Kind.B

    @property
    def kind(self) -> 'Event.Kind':
        """Decides how much the club pays, see event/settlement.py. The leader can correct what ORIS says."""
        return self.Kind(self.kind_override) if self.kind_override else self.kind_from_oris

    @property
    def is_mtbo(self) -> bool:
        return (self.sport or {}).get('oris_id') == oris_choices.SPORT_MTBO

    @property
    def is_foot_orienteering(self) -> bool:
        # Races imported before the sport was stored
        return (self.sport or {}).get('oris_id', oris_choices.SPORT_OB) == oris_choices.SPORT_OB

    @property
    def is_own_race(self) -> bool:
        return (self.organizer_1 or {}).get('abbr') == 'TZL'

    @property
    def is_relay(self):
        return True if self.discipline and self.discipline.get('oris_id') in settings.ORIS_RELAY_RACE_IDS else False

    @property
    def racing_entries(self):
        return self.entries.filter(services_only=False)

    @cached_property
    def results(self) -> typing.Dict[str, Result]:
        # The leader's page asks again after every change of the form
        cache_key = settings.ORIS_RESULTS_CACHE_KEY_PATTERN.format(event_id=self.oris_id)
        results = cache.get(cache_key)
        if results is None:
            results = ORISClient.get_event_results(self.oris_id)
            if results:
                cache.set(cache_key, results, settings.ORIS_RESULTS_CACHE_TIMEOUT)
        return results

    @property
    def has_results(self) -> bool:
        try:
            return bool(self.results)
        except (requests.RequestException, ORISRateLimitExceeded):
            logger.warning(f'Failed to fetch results of event {self}', exc_info=True)
            self.results = {}  # do not ask again for every entry
            return False

    @property
    def is_training(self) -> bool:
        return (
            (self.level or {}).get('oris_id') in settings.ORIS_TRAINING_LEVEL_IDS
            or (self.discipline or {}).get('oris_id') in settings.ORIS_TRAINING_DISCIPLINE_IDS
        )

    @property
    def has_bills_without_costs(self) -> bool:
        """Bills solved before the IS recorded what the club paid."""
        return self.bills_solved and self.entries.exists() and not self.entries.filter(costs__isnull=False).exists()

    @property
    def is_waiting_for_results(self) -> bool:
        """
        Whether the bills should wait: without results nobody knows who did not start.

        A multi-stage event has results only at its stages and its fees do not depend on them.
        """
        if self.bills_solved or self.is_training or self.is_multi_stage:
            return False
        return not self.has_results

    def did_not_start(self, registration_number: str) -> bool:
        if not self.has_results:
            # Missing results do not mean that nobody started
            return False

        result = self.results.get(registration_number)

        if not result:
            return True

        if result.time == 'DNS':
            return True

        return False

    def should_be_handled(self) -> bool:
        if self.handled or self.handled_disabled:
            return False
        
        if self.is_stage:
            return False

        if self.is_relay:
            return self.oris_club_entry_count > 0

        return self.entries.exists()


class EventLeaderRule(BaseModel):
    """The first rule matching the event says who leads it. An empty condition matches everything."""

    position = models.PositiveSmallIntegerField(default=0)
    level = models.PositiveSmallIntegerField(null=True, blank=True, choices=oris_choices.LEVELS, verbose_name=_('Úroveň'))
    region = models.CharField(max_length=5, blank=True, default='', choices=oris_choices.REGIONS, verbose_name=_('Oblast'))
    leader = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, verbose_name=_('Vedoucí'))

    class Meta:
        ordering = ('position', 'pk')

    def __str__(self):
        return f'{self.get_level_display() or "*"} / {self.get_region_display() or "*"}: {self.leader}'

    def matches(self, event: Event) -> bool:
        if self.level is not None and (event.level or {}).get('oris_id') != self.level:
            return False
        # An event of several regions has them in one text, e.g. "JM, VA"
        return not self.region or self.region in [region.strip() for region in event.region.split(',')]


class SharedCost(BaseModel):
    """Cost of a race paid for several people at once, e.g. a bus. It is split equally among them."""

    class Kind(models.TextChoices):
        TRANSPORT = 'TRANSPORT', _('Doprava')
        ACCOMMODATION = 'ACCOMMODATION', _('Ubytování')
        FOOD = 'FOOD', _('Strava')
        OTHER = 'OTHER', _('Jiné')

    class Contribution(models.TextChoices):
        RULES = 'RULES', _('Podle pravidel')
        ALL = 'ALL', _('Všechno')
        NONE = 'NONE', _('Nic')
        FIXED = 'FIXED', _('Částku na osobu')

    event = models.ForeignKey('event.Event', on_delete=models.CASCADE, related_name='shared_costs')
    kind = models.CharField(max_length=20, choices=Kind.choices, verbose_name=_('Druh'))
    name = models.CharField(max_length=255, blank=True, verbose_name=_('Popis pro členy'))
    total = models.DecimalField(
        max_digits=9, decimal_places=2, validators=[MinValueValidator(0)], verbose_name=_('Celkem Kč')
    )
    is_in_event_currency = models.BooleanField(default=False, verbose_name=_('Měna'))
    contribution = models.CharField(
        max_length=20, choices=Contribution.choices, default=Contribution.RULES, verbose_name=_('Klub přispívá')
    )
    fixed_amount = models.PositiveIntegerField(null=True, blank=True, verbose_name=_('Kč na osobu'))
    nights = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1)], verbose_name=_('Nocí'))
    is_in_beds = models.BooleanField(default=True, verbose_name=_('Společné ubytování na postelích, které zajistil klub'))
    entries = models.ManyToManyField('entry.Entry', related_name='shared_costs', verbose_name=_('Koho se to týká'))

    class Meta:
        ordering = ('pk',)

    def __str__(self):
        return self.name or self.get_kind_display()

    @property
    def total_czk(self) -> int:
        return int(self.event.to_czk(self.total) if self.is_in_event_currency else self.total)


class EventPayment(BaseModel):
    """
    Part of an outgoing bank transaction that paid a race. One transaction may pay several races and one race
    may be paid by several transactions. Races billed together have the payments at the first one of them.
    """

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name='payments')
    bank_transaction = models.ForeignKey('account.BankTransaction', on_delete=models.CASCADE, related_name='event_payments')
    amount = models.DecimalField(decimal_places=2, max_digits=9, verbose_name=_('Částka'))
    is_manual = models.BooleanField(default=False)
    # Kept, so that the automatic matching does not assign the same transaction again
    is_removed = models.BooleanField(default=False)

    class Meta:
        unique_together = ('event', 'bank_transaction')
        ordering = ('bank_transaction__date', 'pk')


class EventPaymentOrder(BaseModel):
    """The administrator has sent the treasurer the order to pay a race, or has decided not to send it."""

    class Kind(models.TextChoices):
        TREASURER = 'TREASURER', _('Jen pokladník')
        LEADER = 'LEADER', _('Pokladník a vedoucí závodu')
        ENTERED = 'ENTERED', _('Pokladník a všichni přihlášení')
        SKIPPED = 'SKIPPED', _('Neposílat')

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name='payment_orders')
    sent_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, related_name='+')
    kind = models.CharField(max_length=20, choices=Kind.choices)
    amount = models.DecimalField(decimal_places=2, max_digits=9)
    note = models.TextField(blank=True, default='')
    copies = models.TextField(blank=True, default='')

    class Meta:
        ordering = ('-created', '-pk')

    @property
    def is_skipped(self) -> bool:
        return self.kind == self.Kind.SKIPPED
