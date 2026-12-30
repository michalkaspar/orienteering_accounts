import typing
from collections import Counter
from datetime import date

from django.db import models
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _

from orienteering_accounts.account import perms
from orienteering_accounts.account.models import Account, Transaction
from orienteering_accounts.club_events import relays
from orienteering_accounts.club_events.questions import DRIVER, MULTIPLE, RELAY_CATEGORIES, EventKind, QuestionKind, \
    get_option_price
from orienteering_accounts.core.mixins import has_any_permission
from orienteering_accounts.core.models import BaseModel

CHILD_MAX_AGE = 18


def get_managed_accounts(account: Account) -> typing.List[Account]:
    """
    The account and the children with the same e-mail address, whom the parents sign up. Who reads the mailbox
    can log in as any of these accounts anyway, the link for a new password goes there.
    """
    emails = {email.strip().lower() for email in (account.email, account.email2) if email}
    same_address = Q()
    for email in emails:
        same_address |= Q(email__iexact=email) | Q(email2__iexact=email)
    if not same_address:
        return [account]

    year = timezone.localdate().year
    others = Account.objects.filter(same_address).exclude(pk=account.pk).order_by('last_name', 'first_name')
    return [account] + [other for other in others if other.get_age_in(year) <= CHILD_MAX_AGE]


class ClubEventQuerySet(models.QuerySet):

    def with_dates(self):
        # The date of a relay comes from the race, it can still change in ORIS
        return self.select_related('race', 'leader').annotate(
            first_day=Coalesce('race__date', 'date_from'),
            last_day=Coalesce('race__date', 'date_to', 'date_from'),
        )


class ClubEvent(BaseModel):
    """Event of the club the members sign up for: a training, a trip, relays of a race from ORIS..."""

    kind = models.CharField(max_length=20, choices=EventKind.choices, verbose_name=_('Druh akce'))
    race = models.ForeignKey(
        'event.Event', on_delete=models.PROTECT, null=True, blank=True, related_name='club_events',
        verbose_name=_('Závod z ORISu'),
    )
    own_name = models.CharField(max_length=255, blank=True, verbose_name=_('Název'))
    date_from = models.DateField(null=True, blank=True, verbose_name=_('Kdy'))
    date_to = models.DateField(null=True, blank=True, verbose_name=_('Do (vícedenní)'))
    time_from = models.TimeField(null=True, blank=True, verbose_name=_('Začátek'))
    own_place = models.CharField(max_length=255, blank=True, verbose_name=_('Kde'))
    info = models.TextField(blank=True, verbose_name=_('Informace pro členy'))
    deadline = models.DateTimeField(verbose_name=_('Přihlášky do'))
    leader = models.ForeignKey(
        Account, on_delete=models.PROTECT, related_name='led_club_events', verbose_name=_('Vedoucí'),
        help_text=_('Uvidí přihlášky, telefony a adresy přihlášených.'),
    )
    legs = models.PositiveSmallIntegerField(default=3, verbose_name=_('Počet úseků štafety'))
    teams_published = models.BooleanField(default=False)
    has_fees = models.BooleanField(default=False, verbose_name=_('Něco to stojí'))
    price = models.PositiveIntegerField(null=True, blank=True, verbose_name=_('Vložné na osobu (Kč)'))
    # Since then the accounts of the members are kept in line with the entries
    charged_at = models.DateTimeField(null=True, blank=True)

    objects = ClubEventQuerySet.as_manager()

    class Meta:
        ordering = ('-created',)

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse('club_events:detail', args=[self.pk])

    @property
    def name(self) -> str:
        return self.race.name if self.race else self.own_name

    @property
    def place(self) -> str:
        return self.race.venue if self.race else self.own_place

    @property
    def starts_on(self) -> date:
        return self.race.date if self.race else self.date_from

    @property
    def ends_on(self) -> typing.Optional[date]:
        """Last day of an event that takes several days."""
        return None if self.race or self.date_to == self.date_from else self.date_to

    @property
    def is_relay(self) -> bool:
        return self.kind == EventKind.RELAY

    @property
    def is_closed(self) -> bool:
        return timezone.now() > self.deadline

    @property
    def is_sale(self) -> bool:
        return self.kind == EventKind.SALE

    @property
    def waits_for_charging(self) -> bool:
        return self.has_fees and self.is_closed and not self.charged_at

    def sync_charges(self, author_name: str):
        for signup in self.signups.select_related('account', 'charge'):
            signup.club_event = self
            signup.sync_charge(author_name)

    @cached_property
    def ordered_questions(self) -> typing.List['Question']:
        order = QuestionKind.values
        return sorted(self.questions.all(), key=lambda question: order.index(question.kind))

    def is_managed_by(self, account: Account) -> bool:
        """Personal data of the people who signed up are only for these accounts."""
        return self.leader_id == account.pk or has_any_permission(account, perms.club_event_manage_all_perms)

    @cached_property
    def people(self) -> typing.List['Signup']:
        signups = self.signups.select_related('account', 'leg__team', 'charge')
        for signup in signups:
            signup.club_event = self
        return sorted(signups, key=lambda signup: signup.sorting_key)

    def get_totals(self) -> typing.List[dict]:
        """How many people chose each option."""
        totals = []
        for question in self.ordered_questions:
            counts = Counter()
            for signup in self.people:
                counts.update(signup.get_answers(question.kind))
            total = {
                'label': question.get_kind_display(),
                'options': [(option, counts[option]) for option in question.options],
                'unanswered': 0 if question.is_multiple else sum(
                    not signup.get_answers(question.kind) for signup in self.people),
            }
            if question.kind == QuestionKind.TRANSPORT and DRIVER in question.options:
                total['seats'] = sum(signup.seats or 0 for signup in self.people)
            totals.append(total)
        return totals

    @cached_property
    def relay_categories(self) -> typing.List[str]:
        options = [
            option for question in self.ordered_questions if question.kind == QuestionKind.CATEGORY
            for option in question.options
        ]
        return [option for option in options or RELAY_CATEGORIES if relays.is_relay_category(option)] or ['D21', 'H21']


class Question(models.Model):
    """What the people are asked when they sign up."""

    club_event = models.ForeignKey(ClubEvent, on_delete=models.CASCADE, related_name='questions')
    kind = models.CharField(max_length=20, choices=QuestionKind.choices)
    options = models.JSONField(default=list)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['club_event', 'kind'], name='club_event_question_once')]

    def __str__(self):
        return self.get_kind_display()

    @property
    def is_multiple(self) -> bool:
        return self.kind in MULTIPLE


class Signup(BaseModel):
    """Entry of a member, or of a guest from another club who has no account."""

    club_event = models.ForeignKey(ClubEvent, on_delete=models.CASCADE, related_name='signups')
    account = models.ForeignKey(Account, on_delete=models.CASCADE, null=True, blank=True, related_name='signups')
    created_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, related_name='created_signups')

    # Keys are kinds of the questions, values are texts of the options (a list where more can be chosen)
    answers = models.JSONField(default=dict, blank=True)
    seats = models.PositiveSmallIntegerField(null=True, blank=True)
    note = models.CharField(max_length=500, blank=True, verbose_name=_('Poznámka'))
    own_price = models.PositiveIntegerField(
        null=True, blank=True, verbose_name=_('Jiná cena (Kč)'),
        help_text=_('Jen když má tenhle člověk zaplatit jinak, třeba 0. Jinak nech prázdné.'))
    charge = models.OneToOneField(Transaction, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    guest_name = models.CharField(max_length=150, blank=True, verbose_name=_('Jméno a příjmení'))
    guest_club = models.CharField(max_length=100, blank=True, verbose_name=_('Klub'))
    guest_birthday = models.DateField(null=True, blank=True, verbose_name=_('Datum narození'))
    guest_gender = models.CharField(
        max_length=5, blank=True, choices=Account.Gender.choices, verbose_name=_('Pohlaví'))
    guest_phone = models.CharField(max_length=30, blank=True, verbose_name=_('Telefon'))
    guest_address = models.CharField(max_length=255, blank=True, verbose_name=_('Adresa'))

    class Meta:
        constraints = [models.UniqueConstraint(fields=['club_event', 'account'], name='club_event_signup_once')]

    def __str__(self):
        return self.name

    @property
    def is_guest(self) -> bool:
        return self.account_id is None

    @property
    def name(self) -> str:
        return self.account.full_name if self.account else self.guest_name

    @property
    def sorting_key(self) -> tuple:
        if self.account:
            return self.account.last_name, self.account.first_name
        return self.guest_name.split()[-1], self.guest_name

    @property
    def age(self) -> int:
        year = self.club_event.starts_on.year
        return self.account.get_age_in(year) if self.account else year - self.guest_birthday.year

    @property
    def gender(self) -> str:
        return self.account.gender if self.account else self.guest_gender

    def get_answers(self, question_kind: str) -> typing.List[str]:
        answer = self.answers.get(question_kind) or []
        return answer if isinstance(answer, list) else [answer]

    def get_answer_text(self, question_kind: str) -> str:
        counts = Counter(self.get_answers(question_kind))
        text = ', '.join(option if count == 1 else f'{count}× {option}' for option, count in counts.items())
        if question_kind == QuestionKind.TRANSPORT and self.seats:
            text += f' ({self.seats})'
        return text

    @property
    def answer_texts(self) -> typing.List[str]:
        """One text for each question of the event."""
        return [self.get_answer_text(question.kind) for question in self.club_event.ordered_questions]

    @property
    def summary(self) -> str:
        return ' · '.join(filter(None, self.answer_texts))

    @property
    def price(self) -> int:
        if not self.club_event.has_fees:
            return 0
        if self.own_price is not None:
            return self.own_price
        return (self.club_event.price or 0) + sum(
            get_option_price(option) for question in self.club_event.ordered_questions
            for option in self.get_answers(question.kind))

    @property
    def is_signup(self) -> bool:
        """Tells it from a transaction in the table of the account."""
        return True

    def sync_charge(self, author_name: str):
        """The transaction of the member follows the entry. Guests have no account and pay the leader."""
        charge = self.charge
        if not self.club_event.charged_at or self.is_guest or not self.price:
            self.remove_charge()
            return

        note = ': '.join(filter(None, [self.club_event.name, self.summary]))
        if charge is None:
            charge = Transaction(
                account=self.account, purpose=Transaction.TransactionPurpose.OTHER, author_name=author_name)
        elif charge.amount == -self.price and charge.note == note:
            return
        charge.amount, charge.note = -self.price, note
        charge.save()
        if self.charge_id != charge.pk:
            self.charge = charge
            self.save(update_fields=['charge', 'modified'])

    def remove_charge(self):
        charge = self.charge
        if charge:
            self.charge = None
            self.save(update_fields=['charge', 'modified'])
            charge.delete()

    def withdraw(self):
        self.remove_charge()
        self.delete()

    @property
    def team_text(self) -> str:
        """The published relay the person runs, as the member reads it."""
        if not self.club_event.teams_published or not hasattr(self, 'leg'):
            return ''
        team = self.leg.team
        text = _('Běží %(category)s, %(leg)s. úsek.') % {'category': team.category, 'leg': self.leg.number}
        others = [leg.signup.name for leg in team.ordered_legs if leg.signup_id != self.pk]
        if others:
            text += ' ' + _('Ve štafetě: %(names)s') % {'names': ', '.join(others)}
        return text


class RelayTeam(models.Model):
    club_event = models.ForeignKey(ClubEvent, on_delete=models.CASCADE, related_name='teams')
    category = models.CharField(max_length=80)

    class Meta:
        ordering = ('pk',)

    def __str__(self):
        return self.category

    @cached_property
    def ordered_legs(self) -> typing.List['RelayLeg']:
        legs = self.legs.select_related('signup__account').order_by('number')
        for leg in legs:
            leg.signup.club_event = self.club_event
        return list(legs)

    @property
    def check_result(self) -> relays.TeamCheck:
        return relays.check_team(self.category, [leg.signup for leg in self.ordered_legs], self.club_event.legs)


class RelayLeg(models.Model):
    team = models.ForeignKey(RelayTeam, on_delete=models.CASCADE, related_name='legs')
    number = models.PositiveSmallIntegerField()
    signup = models.OneToOneField(Signup, on_delete=models.CASCADE, related_name='leg')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['team', 'number'], name='relay_leg_once')]

    def __str__(self):
        return f'{self.team} {self.number}'
