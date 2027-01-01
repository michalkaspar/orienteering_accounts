import json
import typing
import uuid
import logging
import re
from collections import defaultdict

from datetime import datetime, date, timedelta
from functools import partial
from decimal import Decimal

import redis
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.db import models, transaction as db_transaction
from django.db.models import Sum, QuerySet, Q, Max
from django.db.models.functions import Coalesce
from django.template.loader import render_to_string
from django.utils import timezone
from django.urls import reverse
from django.utils.translation import ugettext_lazy as _

from orienteering_accounts.core.models import BaseModel
from orienteering_accounts.core.templatetags.core import format_date
from orienteering_accounts.oris import models as oris_models
from orienteering_accounts.oris.client import ORISClient
from orienteering_accounts.core.utils import emails as email_utils
from orienteering_accounts.google.client import client as google_client
from orienteering_accounts.oris.models import UserRanking
from orienteering_accounts.rb.models import Transaction as BankTransactionSchema


logger = logging.getLogger(__name__)


def password_link_valid_for() -> str:
    """How long a password link works, from PASSWORD_RESET_TIMEOUT, e.g. '3 dny'."""
    days = settings.PASSWORD_RESET_TIMEOUT // (60 * 60 * 24)
    if days == 1:
        unit = 'den'
    elif 2 <= days <= 4:
        unit = 'dny'
    else:
        unit = 'dnů'
    return f'{days} {unit}'

# Prefix (kind of the payment) + four digits of the registration number, nothing around
VARIABLE_SYMBOL_PATTERN = re.compile(r"(\d{4})(\d{4})", re.ASCII)


class LazyPermission(object):
    """Descriptor returns function, that check, if permission is in account's cached permissions"""

    def __get__(self, account, objtype=None):
        if not hasattr(account, "_cached_perms") and not account.is_superuser:
            account._cached_perms = {
                x: True
                for x in (
                    account.role.permissions.all().values_list("code", flat=True)
                    if account.role
                    else []
                )
            }

        if account.is_superuser:
            return lambda perm: True

        return lambda perm: account._cached_perms.get(perm, False)


class Permission(BaseModel):
    """Defines what employee can do"""

    name = models.CharField(max_length=255, verbose_name=_("Název"))
    code = models.CharField(
        max_length=256, verbose_name=_("Kód"), db_index=True, unique=True
    )

    def __str__(self):
        return self.name


class Role(BaseModel):
    """Defines, what type of employee has what permissions"""

    name = models.CharField(max_length=256, verbose_name=_("admin-role-name-label"))
    permissions = models.ManyToManyField(
        "account.Permission", related_name="roles", blank=True, verbose_name=_("Práva")
    )

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("accounts:role:list")

    @classmethod
    def get_member_role(cls) -> "Role":
        return cls.objects.get(name="Člen")


def end_of_february(year: int) -> date:
    return date(year, 3, 1) - timedelta(days=1)


class MembershipSeason(BaseModel):
    """Membership fees of one calendar year. Everything that changes between years is edited here, not in the code."""

    year = models.PositiveSmallIntegerField(unique=True, verbose_name=_("Rok"))
    youth_max_age = models.PositiveSmallIntegerField(
        default=18, verbose_name=_("Děti a mládež do věku (včetně)"),
        help_text=_("Počítá se rok sezóny minus ročník narození."),
    )
    full_fee_from_age = models.PositiveSmallIntegerField(
        default=8, verbose_name=_("Plný příspěvek od věku"),
        help_text=_("Mladší děti (Skobičky) platí nižší příspěvek."),
    )
    small_child_fee = models.PositiveIntegerField(
        null=True, blank=True, verbose_name=_("Skobičky (Kč)"),
        help_text=_("Děti mladší než věk pro plný příspěvek. Prázdné = platí stejně jako ostatní děti a výzva se jim neposílá."),
    )
    youth_fee = models.PositiveIntegerField(verbose_name=_("Děti a mládež (Kč)"))
    adult_fee = models.PositiveIntegerField(verbose_name=_("Aktivní dospělí (Kč)"))
    inactive_adult_fee = models.PositiveIntegerField(
        null=True, blank=True, verbose_name=_("Neaktivní dospělí (Kč)"),
        help_text=_("Prázdné = v této sezóně se neaktivní členství nenabízí."),
    )
    half_fee = models.PositiveIntegerField(
        null=True, blank=True, verbose_name=_("Pololetní splátka dětí a mládeže (Kč)"),
        help_text=_("Prázdné = příspěvek nejde platit nadvakrát."),
    )
    # Not used any more: the club decided that the IS does not deal with the family discount
    sibling_discount = models.PositiveIntegerField(default=200, verbose_name=_("Sleva na dítě v rodině (Kč)"))
    extra_section_fee_youth = models.PositiveIntegerField(
        default=0, verbose_name=_("Další sekce, děti 4–14 let (Kč)")
    )
    extra_section_fee_ob_mtbo = models.PositiveIntegerField(
        default=0, verbose_name=_("Další sekce OB nebo MTBO, ostatní (Kč)")
    )
    extra_section_fee_other = models.PositiveIntegerField(
        default=0, verbose_name=_("Další sekce LOB nebo Trail-O, ostatní (Kč)")
    )
    payment_deadline = models.DateField(verbose_name=_("Termín úhrady"))
    info_url = models.URLField(
        blank=True, verbose_name=_("Odkaz na podrobnosti na webu"),
        default="https://www.skob-zlin.cz/oddil/interni-dokumenty/uhrada-clenskych-prispevku-a-dluhu",
    )
    emails_from = models.DateField(verbose_name=_("Výzvy k platbě posílat od"))
    emails_enabled = models.BooleanField(
        default=False, verbose_name=_("Posílat e-maily automaticky"),
        help_text=_("Zapněte až po kontrole částek a náhledu e-mailu."),
    )

    class Meta:
        ordering = ("-year",)

    def __str__(self):
        return str(self.year)

    def get_absolute_url(self):
        return reverse("accounts:season:list")

    @property
    def small_child_max_age(self) -> int:
        return self.full_fee_from_age - 1

    @classmethod
    def for_year(cls, year: int) -> "MembershipSeason":
        """Season of the year, or the closest older one when the year has not been set up yet."""
        season = cls.objects.filter(year__lte=year).first()
        return season or cls(
            year=year, youth_max_age=20, youth_fee=5000, adult_fee=2000, half_fee=2500,
            payment_deadline=end_of_february(year), emails_from=date(year, 1, 1),
        )

    @classmethod
    def ensure_for_year(cls, year: int) -> typing.Tuple["MembershipSeason", bool]:
        """Prepares a new year as a copy of the last one. Its e-mails stay off until somebody checks the amounts."""
        season = cls.objects.filter(year=year).first()
        if season:
            return season, False

        season = cls.for_year(year)
        shift = year - season.year

        def move(day: date) -> date:
            if (day.month, day.day) in ((2, 28), (2, 29)):
                return end_of_february(day.year + shift)
            return day.replace(year=day.year + shift)

        season.pk = None
        season._state.adding = True
        season.payment_deadline = move(season.payment_deadline)
        season.emails_from = move(season.emails_from)
        season.year = year
        season.emails_enabled = False
        season.save()
        return season, True


class PaymentPeriod(BaseModel):
    class Kind(models.TextChoices):
        FULL = "FULL", _("Celý rok")
        FIRST_HALF = "FIRST_HALF", _("1. pololetí")
        SECOND_HALF = "SECOND_HALF", _("2. pololetí")

    # Until then the periods were created by hand
    FIRST_AUTOMATIC_YEAR = 2027

    date_from = models.DateField(verbose_name=_("Platnost od"))
    date_to = models.DateField(verbose_name=_("Platnost do"))
    # Both are filled in only for the periods created automatically
    year = models.PositiveSmallIntegerField(null=True, editable=False)
    kind = models.CharField(max_length=20, choices=Kind.choices, blank=True, default="", editable=False)

    class Meta:
        ordering = ("-date_to",)
        constraints = [
            models.UniqueConstraint(fields=["year", "kind"], name="unique_payment_period_kind_per_year"),
        ]

    def get_absolute_url(self):
        return reverse("accounts:payment_period:list")

    def __str__(self):
        dates = f"{format_date(self.date_from)} - {format_date(self.date_to)}"
        return f"{dates} ({self.get_kind_display()})" if self.kind else dates

    @classmethod
    def get_last_period(cls) -> "PaymentPeriod":
        return cls.objects.order_by("-date_to").first()

    @classmethod
    def ensure_for_year(cls, year: int) -> typing.List["PaymentPeriod"]:
        """
        Creates the three periods of the year unless they exist and returns the new ones.

        They last until the end of February of the next year, because the registration in ČSOS ends then:
        members who paid last year keep their rights while they are paying for the new one.
        """
        if year < cls.FIRST_AUTOMATIC_YEAR:
            return []

        february = end_of_february(year + 1)
        dates = {
            cls.Kind.FULL: (date(year, 1, 1), february),
            cls.Kind.FIRST_HALF: (date(year, 1, 1), date(year, 7, 31)),
            cls.Kind.SECOND_HALF: (date(year, 8, 1), february),
        }
        periods = [
            cls.objects.get_or_create(year=year, kind=kind, defaults={"date_from": date_from, "date_to": date_to})
            for kind, (date_from, date_to) in dates.items()
        ]
        return [period for period, created in periods if created]

    @classmethod
    def get_for_payment(cls, account: "Account", year: int, amount: Decimal) -> typing.Optional["PaymentPeriod"]:
        """Period that a membership payment for the year belongs to. None if the year has no period."""
        cls.ensure_for_year(year)

        if year < cls.FIRST_AUTOMATIC_YEAR:
            return cls.objects.filter(kind="", date_from__year=year).first()

        season = MembershipSeason.for_year(year)
        kind = cls.Kind.FULL

        # Children pay either a half or everything. The closer one counts.
        if (
            season.half_fee
            and amount < Decimal(season.half_fee + season.youth_fee) / 2
            and not account.is_adult_in(year)
            and not account.is_small_child_in(year)
        ):
            first_half_paid = account.transactions.filter(
                purpose=Transaction.TransactionPurpose.CLUB_MEMBERSHIP,
                period__year=year,
                period__kind=cls.Kind.FIRST_HALF,
            ).exists()
            is_second_half = first_half_paid or date.today() >= date(year, 8, 1)
            kind = cls.Kind.SECOND_HALF if is_second_half else cls.Kind.FIRST_HALF

        return cls.objects.get(year=year, kind=kind)


class AccountManager(BaseUserManager):
    def __init__(self, is_active=True, *args, **kwargs):
        self.is_active = is_active
        super().__init__(*args, **kwargs)

    def get_queryset(self, *args, **kwargs):
        qs = super().get_queryset(*args, **kwargs)
        if self.is_active:
            return qs.filter(is_active=True)
        return qs


class Account(PermissionsMixin, AbstractBaseUser, BaseModel):
    USERNAME_FIELD = EMAIL_FIELD = "registration_number"

    class Gender(models.TextChoices):
        MAN = oris_models.Gender.MALE.value, _("Muž")
        WOMAN = oris_models.Gender.FEMALE.value, _("Žena")

    registration_number: str = models.CharField(
        max_length=7, verbose_name=_("Registrační číslo"), unique=True, db_index=True
    )
    gender: Gender = models.CharField(
        max_length=5, choices=Gender.choices, verbose_name=_("Pohlaví")
    )
    licence: str = models.CharField(max_length=5, verbose_name=_("Licence"))
    first_name: str = models.CharField(max_length=50, verbose_name=_("Křestní jméno"))
    last_name: str = models.CharField(max_length=50, verbose_name=_("Příjmení"))
    si: str = models.CharField(max_length=30, verbose_name=_("SI"))
    born_year: int = models.PositiveIntegerField(verbose_name=_("Ročník"))
    is_late_with_club_membership_payment = models.BooleanField(default=False)
    removed_from_google_workspace = models.BooleanField(default=False)
    init_balance = models.DecimalField(
        decimal_places=2, max_digits=9, default=Decimal(0)
    )
    leader_key = models.UUIDField(null=True)
    email = models.EmailField(null=True)
    email2 = models.EmailField(blank=True)
    is_active = models.BooleanField(default=True)
    leader_priority = models.PositiveSmallIntegerField(default=0)
    clubroom_chip_number = models.CharField(
        max_length=255, blank=True, verbose_name=_("Číslo čipu od klubovny")
    )

    # ORIS fields
    oris_id: int = models.PositiveIntegerField(unique=True)
    oris_paid: int = models.PositiveSmallIntegerField(verbose_name=_("ORIS Paid"))
    oris_club_id: int = models.PositiveIntegerField()  # TODO enum
    oris_club_member_id = models.PositiveIntegerField(null=True)
    oris_fee: int = models.PositiveIntegerField()  # TODO enum

    role = models.ForeignKey(
        "account.Role",
        null=True,
        related_name="accounts",
        on_delete=models.PROTECT,
        verbose_name=_("Role"),
    )

    key = models.UUIDField(default=uuid.uuid4)

    is_inactive_member = models.BooleanField(
        default=False, verbose_name=_("Neaktivní dospělý"),
        help_text=_("Platí nižší příspěvek, klub mu nepřispívá na startovné."),
    )

    is_member_without_registration = models.BooleanField(
        default=False, verbose_name=_("Člen bez registrace do sekce"),
        help_text=_("Například rodič nebo funkcionář. Kontrola členů ho nehlásí jako neregistrovaného."),
    )

    ifperm = LazyPermission()
    objects = AccountManager()
    all_objects = AccountManager(is_active=False)

    def __str__(self):
        return self.full_name_inv

    @classmethod
    def upsert_from_oris(cls, registered_user):
        account, created = cls.all_objects.update_or_create(
            registration_number=registered_user.registration_number,
            defaults=registered_user.dict(),
        )

        club_member = ORISClient.get_club_member(account.oris_id)

        if club_member.email != account.email:
            if account.email:
                account.remove_from_google_workspace_group()
            account.email = club_member.email
            account.save(
                update_fields=["email"]
            )  # We update only email from ORIS club member at the moment
            account.add_to_google_workspace_group()

        if account.oris_club_member_id != club_member.id:
            account.oris_club_member_id = club_member.id
            account.save(update_fields=["oris_club_member_id"])

        if created:
            account.role = Role.get_member_role()
            account.send_account_created_info_email()
            account.save()

    @classmethod
    def get_new_oris_members(cls) -> typing.List[oris_models.ClubMember]:
        """People whose membership of our club in ORIS is valid today and who have no account yet."""
        existing = cls.all_objects.values_list("oris_id", "registration_number")
        oris_ids = {oris_id for oris_id, _number in existing}
        numbers = {number for _oris_id, number in existing}

        new_members = []
        for club_member in ORISClient.get_club_members().values():
            if (
                not club_member.is_valid_on(date.today())
                or club_member.user_id in oris_ids
                or club_member.registration_number in numbers
            ):
                continue
            if not club_member.registration_number:
                # It is the login and a part of the variable symbol, there is no account without it
                logger.warning(f"ORIS member {club_member.user_id} has no registration number yet, skipping")
                continue
            new_members.append(club_member)
        return new_members

    @classmethod
    def create_from_oris_member(cls, club_member: oris_models.ClubMember) -> "Account":
        """
        Account of a member who is not registered in any section yet. The licence and the other details
        of the registration are filled in by upsert_from_oris once the member appears among registered users.
        """
        account = cls.all_objects.create(
            registration_number=club_member.registration_number,
            oris_id=club_member.user_id,
            oris_club_member_id=club_member.id,
            oris_club_id=settings.CLUB_ID,
            first_name=club_member.first_name,
            last_name=club_member.last_name,
            gender=club_member.gender,
            si=club_member.si,
            born_year=club_member.birthday.year % 100,  # two digits, the same as in the ORIS registrations
            email=club_member.email or None,
            licence="",
            oris_paid=0,
            oris_fee=0,
            role=Role.get_member_role(),
            removed_from_google_workspace=True,  # cleared by add_to_google_workspace_group
        )
        # The account is kept even when Google or the mail server is down
        for action in (account.add_to_google_workspace_group, account.send_account_created_info_email):
            try:
                action()
            except Exception:
                logger.exception(f"{action.__name__} failed for the new account {account.registration_number}")
        return account

    @property
    def full_name(self):
        return f"{self.first_name} {self.last_name}"

    @property
    def full_name_inv(self):
        return f"{self.last_name} {self.first_name}"

    @property
    def oidc_email(self) -> str:
        if not settings.OIDC_EMAIL_DOMAIN:
            raise ImproperlyConfigured(
                "PROJECT_OIDC_EMAIL_DOMAIN must be set to build the e-mail address sent to OpenID Connect clients."
            )
        return f"{self.registration_number}@{settings.OIDC_EMAIL_DOMAIN}".lower()

    def ensure_leader_key(self):
        if not self.leader_key:
            self.leader_key = uuid.uuid4()
            self.save(update_fields=['leader_key'])

    @property
    def balance(self) -> Decimal:
        return self.init_balance + Decimal(
            str(
                self.transactions.exclude(
                    purpose=Transaction.TransactionPurpose.CLUB_MEMBERSHIP
                ).aggregate(balance=Coalesce(Sum("amount"), Decimal(0)))["balance"]
            )
        )

    @property
    def balance_without_entries(self) -> Decimal:
        return self.init_balance + Decimal(
            str(
                self.transactions.exclude(
                    purpose=Transaction.TransactionPurpose.CLUB_MEMBERSHIP
                )
                .exclude(origin_entry__isnull=False)
                .aggregate(balance=Coalesce(Sum("amount"), Decimal(0)))["balance"]
            )
        )

    @property
    def club_membership_paid(self):
        today = date.today()
        return self.transactions.filter(
            purpose=Transaction.TransactionPurpose.CLUB_MEMBERSHIP,
            period__date_to__gte=today,
        ).exists()

    def _membership_transactions(self, year: int) -> QuerySet["Transaction"]:
        return self.transactions.filter(
            purpose=Transaction.TransactionPurpose.CLUB_MEMBERSHIP, period__date_from__year=year
        )

    def has_membership_payment(self, year: int) -> bool:
        return self._membership_transactions(year).exists()

    def owes_second_half(self, year: int) -> bool:
        kinds = set(self._membership_transactions(year).values_list("period__kind", flat=True))
        return kinds == {PaymentPeriod.Kind.FIRST_HALF.value}

    @property
    def membership_paid_to_date(self):
        return self.transactions.filter(
            purpose=Transaction.TransactionPurpose.CLUB_MEMBERSHIP,
        ).aggregate(max_date=Max("period__date_to"))["max_date"]

    @property
    def debts_paid(self):
        return self.balance >= Decimal(0)

    @property
    def can_enter_races(self) -> bool:
        """
        The only rule for entry rights in ORIS: the membership is paid (or its payment is not late yet)
        AND the balance is above the limit. Every place that restores the rights has to ask here.
        """
        membership_ok = self.club_membership_paid or not self.is_late_with_club_membership_payment
        return membership_ok and self.balance > Decimal(str(settings.MAXIMUM_NEGATIVE_BALANCE))

    def restore_entry_rights(self):
        self.add_entry_rights_in_oris()
        if self.is_late_with_club_membership_payment:
            self.is_late_with_club_membership_payment = False
            self.save(update_fields=["is_late_with_club_membership_payment"])
        self.send_entry_rights_restored_info_email()

    def add_entry_rights_in_oris(self):
        ORISClient.set_club_entry_rights(self.oris_id, self.oris_club_member_id, can_entry_self=True)

    def remove_entry_rights_in_oris(self):
        ORISClient.set_club_entry_rights(self.oris_id, self.oris_club_member_id, can_entry_self=False)

    @classmethod
    def waiting_for_payment(cls) -> Q:
        """
        New accounts created from the ORIS membership (no licence yet) keep their entry rights and Google group
        for a while: the first payment comes without the registration number and is assigned by hand.
        """
        return Q(licence="", created__gte=timezone.now() - timedelta(days=settings.NEW_ACCOUNT_GRACE_DAYS))

    @classmethod
    def get_accounts_to_remove_entry_rights_in_oris(cls) -> QuerySet["Account"]:
        for account in cls.objects.filter(is_late_with_club_membership_payment=False).exclude(cls.waiting_for_payment()):
            if not account.club_membership_paid:
                yield account

    @classmethod
    def get_accounts_to_remove_from_google_workspace(cls) -> QuerySet["Account"]:
        today = date.today()
        for account in cls.all_objects.filter(removed_from_google_workspace=False).exclude(cls.waiting_for_payment()):
            if not account.transactions.filter(
                purpose=Transaction.TransactionPurpose.CLUB_MEMBERSHIP,
                period__date_to__gte=today - timedelta(weeks=12),
            ).exists():
                yield account

    def get_transactions_descendant(
        self, filters: Q = None
    ) -> typing.List["Transaction"]:
        from orienteering_accounts.entry.models import EntryCost

        qs = self.transactions.order_by("-created")

        if filters:
            qs = qs.filter(filters)

        other_debts_by_origin_entry_id: dict[int, typing.List[Transaction]] = (
            defaultdict(list)
        )

        for other_entry_transaction in qs.filter(
            purpose=Transaction.TransactionPurpose.ENTRY_OTHER,
            origin_entry__isnull=False,
        ):
            other_debts_by_origin_entry_id[
                other_entry_transaction.origin_entry_id
            ].append(other_entry_transaction)

        costs_by_entry_id = defaultdict(list)
        for cost in EntryCost.objects.filter(entry__account=self, entry__event__bills_solved=True):
            costs_by_entry_id[cost.entry_id].append(cost)

        transactions = []

        for transaction in qs.exclude(
            purpose=Transaction.TransactionPurpose.ENTRY_OTHER,
            origin_entry__isnull=False,
        ):
            transaction.other_debts = other_debts_by_origin_entry_id.get(
                transaction.origin_entry_id, []
            )
            transaction.costs = (
                costs_by_entry_id.get(transaction.origin_entry_id, [])
                if transaction.is_entry and not transaction.is_future else []
            )
            # For ENTRY transactions with linked other debts, precompute total amount (base + others)
            if (
                transaction.purpose == Transaction.TransactionPurpose.ENTRY
                and transaction.other_debts
            ):
                others_sum = sum(
                    (d.amount for d in transaction.other_debts), Decimal("0")
                )
                transaction.total_with_others = (
                    transaction.amount or Decimal("0")
                ) + others_sum
            transactions.append(transaction)

        return transactions

    def get_transactions_descendant_this_year(self) -> typing.List["Transaction"]:
        return self.get_transactions_descendant(
            filters=Q(created__year=datetime.now().year)
        )

    def get_transactions_descendant_other(self) -> typing.List["Transaction"]:
        # Return all transactions except those from the current year
        return self.get_transactions_descendant(
            filters=~Q(created__year=datetime.now().year)
        )

    def get_transactions_other_sum(self) -> Decimal:
        """Calculate the sum of all transactions from previous years (excluding current year)"""
        result = (
            self.transactions.filter(~Q(created__year=datetime.now().year))
            .exclude(purpose=Transaction.TransactionPurpose.CLUB_MEMBERSHIP)
            .aggregate(total=Coalesce(Sum("amount"), Decimal(0)))
        )
        return Decimal(str(self.init_balance + result["total"]))

    @property
    def debts_payment_qr_url(self):
        return f"https://api.paylibo.com/paylibo/generator/czech/image?accountNumber={settings.CLUB_BANK_ACCOUNT_NUMBER}&bankCode={settings.CLUB_BANK_CODE}&amount={self.debts_payment_amount}&currency=CZK&message={self.debts_payment_message}&size=200&vs={self.debts_variable_symbol}"

    @property
    def debts_payment_qr_url_no_amount(self):
        """QR code URL for debt payment without amount (keeps variable symbol for automatic matching)"""
        return f"https://api.paylibo.com/paylibo/generator/czech/image?accountNumber={settings.CLUB_BANK_ACCOUNT_NUMBER}&bankCode={settings.CLUB_BANK_CODE}&currency=CZK&message={self.debts_payment_message}&size=200&vs={self.debts_variable_symbol}"

    @property
    def debts_payment_message(self):
        return f"OP Mistrovské soutěže {self.full_name}"

    @property
    def debts_variable_symbol(self):
        number = self.registration_number.replace("TZL", "")
        return f"1000{number}"

    @property
    def club_membership_variable_symbol(self):
        return self.get_membership_variable_symbol(datetime.now().year)

    def get_membership_variable_symbol(self, year: int) -> str:
        number = self.registration_number.replace("TZL", "")
        return f"{year}{number}"

    def get_membership_qr_url(self, year: int, amount: int) -> str:
        return f"https://api.paylibo.com/paylibo/generator/czech/image?accountNumber={settings.CLUB_BANK_ACCOUNT_NUMBER}&bankCode={settings.CLUB_BANK_CODE}&amount={amount}&currency=CZK&message={self.club_membership_payment_message}&size=200&vs={self.get_membership_variable_symbol(year)}"

    @property
    def club_membership_payment_message(self):
        return f"OP {self.full_name}"

    @property
    def club_membership_payment_amount(self):
        return Decimal(self.get_membership_fee(datetime.now().year))

    def get_membership_fee(self, year: int) -> int:
        season = MembershipSeason.for_year(year)
        if self.is_small_child_in(year):
            return season.small_child_fee
        if not self.is_adult_in(year):
            return season.youth_fee
        if self.is_inactive_in(year):
            return season.inactive_adult_fee
        return season.adult_fee

    @property
    def rest_club_membership_payment_amount(self):
        season = MembershipSeason.for_year(datetime.now().year)
        return Decimal(season.half_fee or 0)

    def get_minimum_membership_payment(self, year: int) -> Decimal:
        """Children and youth may pay in two halves"""
        season = MembershipSeason.for_year(year)
        if self.is_adult_in(year) or self.is_small_child_in(year) or not season.half_fee:
            return Decimal(self.get_membership_fee(year))
        return Decimal(season.half_fee)

    def _uncovered_membership_payments(self) -> QuerySet["Transaction"]:
        return self.transactions.filter(
            purpose=Transaction.TransactionPurpose.CLUB_MEMBERSHIP,
            period__isnull=True,
            origin_bank_transaction__isnull=False,
            created__year=datetime.now().year,
        )

    def covers_membership(self, amount: Decimal, period: PaymentPeriod) -> bool:
        """
        Whether a new payment, together with the earlier incomplete ones of this year, pays the membership.
        If it does, the earlier payments get the period as well.
        """
        if self.transactions.filter(
            purpose=Transaction.TransactionPurpose.CLUB_MEMBERSHIP, period=period
        ).exists():
            return True

        earlier = self._uncovered_membership_payments()
        total = amount + sum((payment.amount for payment in earlier), Decimal(0))
        if total < self.get_minimum_membership_payment(period.year or period.date_from.year):
            return False

        earlier.update(period=period)
        return True

    @property
    def debts_payment_amount(self):
        if self.balance >= 0:
            return Decimal("0")
        return -self.balance.quantize(Decimal("1"))

    @property
    def club_membership_payment_qr_url(self):
        return f"https://api.paylibo.com/paylibo/generator/czech/image?accountNumber={settings.CLUB_BANK_ACCOUNT_NUMBER}&bankCode={settings.CLUB_BANK_CODE}&amount={self.club_membership_payment_amount}&currency=CZK&message={self.club_membership_payment_message}&size=200&vs={self.club_membership_variable_symbol}"

    @property
    def rest_club_membership_payment_qr_url(self):
        return f"https://api.paylibo.com/paylibo/generator/czech/image?accountNumber={settings.CLUB_BANK_ACCOUNT_NUMBER}&bankCode={settings.CLUB_BANK_CODE}&amount={self.rest_club_membership_payment_amount}&currency=CZK&message={self.club_membership_payment_message}&size=200&vs={self.club_membership_variable_symbol}"

    @property
    def is_adult(self):
        return self.is_adult_in(datetime.now().year)

    def get_age_in(self, year: int) -> int:
        """Age reached during the year. ORIS sends the year of birth with two digits."""
        born_year = (
            self.born_year + 2000
            if self.born_year <= datetime.now().year - 2000
            else self.born_year + 1900
        )
        return year - born_year

    def is_adult_in(self, year: int) -> bool:
        return self.get_age_in(year) > MembershipSeason.for_year(year).youth_max_age

    def is_small_child_in(self, year: int) -> bool:
        season = MembershipSeason.for_year(year)
        return season.small_child_fee is not None and self.get_age_in(year) < season.full_fee_from_age

    def is_inactive_in(self, year: int) -> bool:
        return (
            self.is_inactive_member
            and self.is_adult_in(year)
            and MembershipSeason.for_year(year).inactive_adult_fee is not None
        )

    @property
    def email_recipients(self) -> typing.List[str]:
        if self.email2:
            return [self.email, self.email2]
        return [self.email]

    @property
    def skip_emails(self):
        return self.registration_number in settings.EMAIL_SKIP_REGISTRATION_NUMBERS

    def render_payment_info_email(self, season: MembershipSeason, is_reminder: bool = False) -> str:
        context = {
            "account": self,
            "season": season,
            "is_reminder": is_reminder,
            "is_adult": self.is_adult_in(season.year),
            "is_inactive": self.is_inactive_in(season.year),
            "is_small_child": self.is_small_child_in(season.year),
            "youth_born_from": season.year - season.youth_max_age,
            "youth_born_to": season.year - season.full_fee_from_age,
            "small_child_born_from": season.year - season.full_fee_from_age + 1,
            "fee": self.get_membership_fee(season.year),
            "variable_symbol": self.get_membership_variable_symbol(season.year),
            "qr_url": self.get_membership_qr_url(season.year, self.get_membership_fee(season.year)),
            "age": self.get_age_in(season.year),
            "rights_from": end_of_february(season.year) + timedelta(days=1),
            "club_bank_account_number": f"{settings.CLUB_BANK_ACCOUNT_NUMBER}/{settings.CLUB_BANK_CODE}",
        }
        return render_to_string("emails/account_payment_info.html", context)

    def send_payment_info_email(self, season: MembershipSeason = None, is_reminder: bool = False):
        if self.skip_emails:
            return

        season = season or MembershipSeason.for_year(datetime.now().year)
        html_content = self.render_payment_info_email(season, is_reminder)
        prefix = "Připomínka: platba" if is_reminder else "Platba"

        email_utils.send_email(
            recipient_list=self.email_recipients,
            subject=f"{prefix} oddílových příspěvků {season.year} - {self.full_name} {self.registration_number}",
            html_content=html_content,
        )

    def send_rest_payment_info_email(self):
        if self.skip_emails:
            return

        context = {
            "account": self,
            "club_bank_account_number": f"{settings.CLUB_BANK_ACCOUNT_NUMBER}/{settings.CLUB_BANK_CODE}",
        }

        html_content = render_to_string(
            "emails/account_rest_payment_info.html", context
        )

        email_utils.send_email(
            recipient_list=self.email_recipients,
            subject=f"Platba oddílových příspěvků druhé pololetí - {self.full_name} {self.registration_number}",
            html_content=html_content,
        )

    def send_debts_payment_info_email(self):
        if self.skip_emails:
            return

        if self.balance >= 0:
            return

        context = {
            "account": self,
            "club_bank_account_number": f"{settings.CLUB_BANK_ACCOUNT_NUMBER}/{settings.CLUB_BANK_CODE}",
            "domain": settings.PROJECT_DOMAIN,
        }

        html_content = render_to_string(
            "emails/account_debts_payment_info.html", context
        )

        email_utils.send_email(
            recipient_list=self.email_recipients,
            subject=f"Upozornění na záporný zůstatek v IS - {self.full_name} {self.registration_number}",
            html_content=html_content,
        )

    def send_entry_rights_removed_info_email(self):
        if self.skip_emails:
            return

        context = {
            "account": self,
            "club_bank_account_number": f"{settings.CLUB_BANK_ACCOUNT_NUMBER}/{settings.CLUB_BANK_CODE}",
            "domain": settings.PROJECT_DOMAIN,
        }

        html_content = render_to_string(
            "emails/account_entry_rights_removed_info.html", context
        )

        email_utils.send_email(
            recipient_list=self.email_recipients,
            subject=f"Odebrání přihlašovacích práv v ORIS - {self.full_name} {self.registration_number}",
            html_content=html_content,
        )

    def send_entry_rights_restored_info_email(self):
        if self.skip_emails:
            return

        context = {"account": self, "domain": settings.PROJECT_DOMAIN}

        html_content = render_to_string(
            "emails/account_entry_rights_restored_info.html", context
        )

        email_utils.send_email(
            recipient_list=self.email_recipients,
            subject=f"Odblokování přihlašovacích práv v ORIS - {self.full_name} {self.registration_number}",
            html_content=html_content,
        )

    def send_account_created_info_email(self):
        context = {"account": self}

        html_content = render_to_string("emails/account_created_info.html", context)

        email_utils.send_email(
            recipient_list=settings.ACCOUNT_CREATED_EMAILS_SEND_TO,
            subject=f"Nový účet v IS - {self.full_name} {self.registration_number}",
            html_content=html_content,
        )

    def send_unregistered_membership_payment_email(self):
        context = {"account": self}

        html_content = render_to_string(
            "emails/unregistered_membership_payment.html", context
        )

        email_utils.send_email(
            recipient_list=settings.ACCOUNT_CREATED_EMAILS_SEND_TO,
            subject=f"Příspěvek od neregistrovaného člena - {self.full_name} {self.registration_number}",
            html_content=html_content,
        )

    def send_partial_membership_payment_email(self, amount, year: int):
        """Runs after the commit, an e-mail failure must not cost the payment."""
        context = {
            "account": self,
            "amount": amount,
            "minimum": self.get_minimum_membership_payment(year),
        }

        try:
            email_utils.send_email(
                recipient_list=settings.EVENT_PAYMENT_EMAILS_SEND_TO,
                subject=f"Neúplný příspěvek - {self.full_name} {self.registration_number}",
                html_content=render_to_string("emails/partial_membership_payment.html", context),
            )
        except Exception:
            logger.exception(f"Failed to send partial membership payment email for {self.registration_number}")

    def send_password_link_email(self, url: str, sent_by_admin: bool = False) -> None:
        context = {
            "account": self, "url": url, "valid_for": password_link_valid_for(), "sent_by_admin": sent_by_admin,
        }

        html_content = render_to_string("emails/password_link.html", context)

        email_utils.send_email(
            recipient_list=self.email_recipients,
            subject=f"Nastavení hesla do IS - {self.full_name} {self.registration_number}",
            html_content=html_content,
        )

    def get_absolute_url(self):
        return reverse("accounts:detail", args=[self.pk])

    def add_to_google_workspace_group(
        self, group_email: str = settings.GOOGLE_GROUP_MEMBERS
    ):
        for email in filter(None, self.email_recipients):
            google_client.add_member(email, group_email=group_email)
        self.removed_from_google_workspace = False
        self.save(update_fields=["removed_from_google_workspace"])

    def remove_from_google_workspace_group(
        self,
        group_email: str = settings.GOOGLE_GROUP_MEMBERS,
        emails: typing.List[str] = None,
    ):
        """
        Without ``emails`` the member leaves the group, otherwise only the given old addresses do.
        An address that another active member (typically of the same family) still uses stays there.
        """
        member_leaves = emails is None

        for email in filter(None, self.email_recipients if member_leaves else emails):
            users = Account.objects.filter(
                Q(email__iexact=email) | Q(email2__iexact=email),
                removed_from_google_workspace=False,
            )
            if member_leaves:
                users = users.exclude(pk=self.pk)
            if not users.exists():
                google_client.delete_member(email, group_email=group_email)

        if member_leaves:
            self.removed_from_google_workspace = True
            self.save(update_fields=["removed_from_google_workspace"])

    def update_google_workspace_emails(self, emails_before: typing.List[str]):
        """Replaces the old addresses of the member in the group by the current ones."""
        emails = [self.email, self.email2]
        if emails == emails_before:
            return
        self.remove_from_google_workspace_group(emails=[email for email in emails_before if email not in emails])
        if self.is_active and not self.removed_from_google_workspace:
            self.add_to_google_workspace_group()

    @classmethod
    def process_bank_transaction(
        cls,
        bank_transaction: BankTransactionSchema,
        payment_period: PaymentPeriod,
        oris_registered_numbers: set = None,
    ):
        variable_symbol = bank_transaction.variable_symbol
        amount = bank_transaction.amount.value

        # Extract sender name and receiver note from bank transaction
        sender_name = ""
        receiver_note = ""
        try:
            if bank_transaction.entryDetails.transactionDetails.relatedParties.counterParty:
                sender_name = (
                    bank_transaction.entryDetails.transactionDetails.relatedParties.counterParty.name
                    or ""
                )
        except AttributeError:
            pass

        try:
            if bank_transaction.entryDetails.transactionDetails.remittanceInformation:
                remittance = bank_transaction.entryDetails.transactionDetails.remittanceInformation
                receiver_note = (
                    remittance.unstructured or remittance.originatorMessage or ""
                )
        except AttributeError:
            pass

        # Default values for all transactions
        account = None
        purpose = BankTransaction.BankTransactionPurpose.UNKNOWN
        charged = False

        # Try to match transaction to an account if we have valid data
        if variable_symbol and amount > 0:
            debts_variable_symbol_prefixes = ("1000", "1001")
            current_year = datetime.now().year
            club_membership_variable_symbol_prefixes = (
                str(current_year),
                str(current_year - 1),
            )
            if datetime.now().month == 12:
                # Some members pay for the next year already in December
                club_membership_variable_symbol_prefixes += (str(current_year + 1),)

            variable_symbol = variable_symbol.strip().lstrip("0")
            match = VARIABLE_SYMBOL_PATTERN.fullmatch(variable_symbol)
            prefix, registration_number = match.groups() if match else (None, None)

            if prefix in (
                debts_variable_symbol_prefixes
                + club_membership_variable_symbol_prefixes
            ):
                account = cls.all_objects.filter(
                    registration_number=f"TZL{registration_number}"
                ).first()

                if account:
                    charged = True
                    transaction_kwargs = {
                        "amount": amount,
                        "note": "Importováno z IB.",
                        "author_name": "Systém",
                    }

                    if prefix in club_membership_variable_symbol_prefixes:
                        # Membership payment
                        year = int(variable_symbol[:4])
                        if year < current_year and account.has_membership_payment(year):
                            # Last year is paid already: the member only reused the old variable symbol
                            year = current_year

                        transaction_kwargs.update(
                            purpose=Transaction.TransactionPurpose.CLUB_MEMBERSHIP,
                            period=PaymentPeriod.get_for_payment(account, year, Decimal(str(amount))) or payment_period,
                        )
                        purpose = BankTransaction.BankTransactionPurpose.CLUB_MEMBERSHIP

                        logger.info(
                            "Processed and charged entry bank transactions",
                            extra={"account": account, "amount": amount},
                        )
                    else:
                        transaction_kwargs.update(
                            purpose=Transaction.TransactionPurpose.DEBTS
                        )
                        purpose = BankTransaction.BankTransactionPurpose.DEBTS
                        logger.info(
                            "Processed and charged debts bank transactions",
                            extra={"account": account, "amount": amount},
                        )

        # Save ALL bank transactions, regardless of whether we found a matching account
        bank_transaction_obj, created = BankTransaction.objects.get_or_create(
            remote_id=bank_transaction.entryReference,
            defaults=dict(
                date=bank_transaction.valueDate,
                account=account,
                amount=amount,
                charged=charged,
                transaction_data=bank_transaction.dict(),
                purpose=purpose,
                sender_name=sender_name,
                receiver_note=receiver_note,
            ),
        )

        # Only create account transaction if we found a matching account and transaction was newly created
        if created and account and charged:
            transaction_kwargs["origin_bank_transaction"] = bank_transaction_obj

            if (
                purpose == BankTransaction.BankTransactionPurpose.CLUB_MEMBERSHIP
                and transaction_kwargs["period"]
                and not account.covers_membership(Decimal(str(amount)), transaction_kwargs["period"])
            ):
                # The money is recorded, but without a period the membership does not count as paid
                period = transaction_kwargs["period"]
                transaction_kwargs["period"] = None
                db_transaction.on_commit(
                    partial(account.send_partial_membership_payment_email, amount, period.year or period.date_from.year)
                )

            account.transactions.create(**transaction_kwargs)

            if purpose == BankTransaction.BankTransactionPurpose.CLUB_MEMBERSHIP:
                if not account.is_active:
                    account.is_active = True
                    account.save(update_fields=["is_active"])

                db_transaction.on_commit(
                    partial(account.finish_membership_payment, oris_registered_numbers)
                )

    def finish_membership_payment(self, oris_registered_numbers: set = None):
        """
        Calls to other services after a membership payment. They run once the payment is committed
        and never raise, so an outage of Google or of the mail server cannot cost the payment.
        """
        if self.removed_from_google_workspace:
            try:
                self.add_to_google_workspace_group()
            except Exception:
                # The flag stays set, remove_from_googlespace tries it again every day
                logger.exception(f"Failed to add {self.registration_number} to Google group after payment")

        # Check if user is registered in ORIS for the current season
        if oris_registered_numbers and self.registration_number not in oris_registered_numbers:
            logger.warning(
                "Club membership payment received from user not registered in ORIS",
                extra={"account": self, "registration_number": self.registration_number},
            )
            try:
                self.send_unregistered_membership_payment_email()
            except Exception:
                logger.exception(f"Failed to send unregistered member email for {self.registration_number}")

    @property
    def rankings(self) -> typing.List[typing.Tuple[str, UserRanking]]:
        """Name and position in the forest and in the sprint ranking, only those where the member is."""
        ranking_db_client = redis.StrictRedis.from_url(
            f"{settings.REDIS_LOCATION}/{settings.REDIS_RANKING_DB_NUMBER}"
        )
        rankings = [
            (_("Lesní ranking"), ranking_db_client.hget(settings.REDIS_CLUB_USER_FOREST_RANKING_KEY, self.registration_number)),
            (_("Sprintový ranking"), ranking_db_client.hget(settings.REDIS_CLUB_USER_RANKING_KEY, self.registration_number)),
        ]
        return [(name, UserRanking(**json.loads(ranking))) for name, ranking in rankings if ranking]

    @property
    def race_support(self) -> typing.Optional[dict]:
        """What the races of the last settled year cost the member and how much the club paid."""
        from orienteering_accounts.entry.models import EntryCost

        costs = EntryCost.objects.filter(entry__account=self, entry__event__bills_solved=True)
        last_date = costs.aggregate(last=Max("entry__event__date"))["last"]
        if not last_date:
            return None

        rows = costs.filter(entry__event__date__year=last_date.year).values("kind").annotate(
            price=Sum("price"), club=Sum("club_amount")
        )
        amounts = {row["kind"]: row for row in rows}
        kinds = [
            {"name": label, "club": amounts[kind]["club"], "member": amounts[kind]["price"] - amounts[kind]["club"]}
            for kind, label in EntryCost.Kind.choices if kind in amounts
        ]
        return {
            "year": last_date.year,
            "kinds": kinds,
            "club": sum(kind["club"] for kind in kinds),
            "member": sum(kind["member"] for kind in kinds),
        }


class YearEndRanking(BaseModel):
    """
    Position of a member in the ranking on December 31. The club contributes to accommodation by it the whole
    next year, while the ranking in Redis is replaced every month.
    """

    account = models.ForeignKey("account.Account", on_delete=models.CASCADE, related_name="year_end_rankings")
    year = models.PositiveSmallIntegerField()
    position = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["account", "year"], name="unique_year_end_ranking"),
        ]


class Transaction(BaseModel):
    class TransactionPurpose(models.TextChoices):
        CLUB_MEMBERSHIP = "CLUB_MEMBERSHIP", _("Oddílový příspěvek")
        OTHER = "JINÉ", _("Jiné")
        DEBTS = "DLUHY", _("Kredity")
        ENTRY = "ENTRY", _("Účast na závodech")
        ENTRY_OTHER = "ENTRY_OTHER", _("Další náklady na závodech")

    account = models.ForeignKey(
        "account.Account", on_delete=models.CASCADE, related_name="transactions"
    )
    period = models.ForeignKey(
        "account.PaymentPeriod",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        verbose_name=_("Období"),
    )
    amount = models.DecimalField(
        decimal_places=2, max_digits=9, verbose_name=_("Částka")
    )
    purpose = models.CharField(
        max_length=50,
        choices=TransactionPurpose.choices,
        default=TransactionPurpose.CLUB_MEMBERSHIP,
        verbose_name=_("Účel transakce"),
    )
    note = models.TextField(verbose_name=_("Poznámka"), blank=True, default="")
    origin_entry = models.ForeignKey(
        "entry.Entry", on_delete=models.SET_NULL, null=True, related_name="transactions"
    )
    origin_bank_transaction = models.ForeignKey(
        "account.BankTransaction",
        on_delete=models.SET_NULL,
        null=True,
        related_name="transactions",
    )
    author_name = models.CharField(
        max_length=255, verbose_name=_("Autor změny"), blank=True, default=""
    )
    is_future = models.BooleanField(default=False, verbose_name=_("Budoucí transakce"))

    def __str__(self):
        return f"{self.account} {self.get_purpose_display()} {self.amount}"

    def get_absolute_url(self):
        return reverse("accounts:detail", args=[self.account.pk])

    @property
    def is_event(self):
        return self.purpose in [
            self.TransactionPurpose.ENTRY,
            self.TransactionPurpose.ENTRY_OTHER,
        ]

    @property
    def is_entry(self) -> bool:
        return self.purpose == self.TransactionPurpose.ENTRY

    @property
    def is_club_membership(self):
        return self.purpose == self.TransactionPurpose.CLUB_MEMBERSHIP

    @property
    def is_bank_transaction(self) -> bool:
        return self.origin_bank_transaction is not None

    @property
    def title(self) -> str:
        if self.is_event and self.origin_entry:
            return str(self.origin_entry.event)
        return str(self.get_purpose_display())

    def get_remaining_race_costs(self) -> QuerySet["Transaction"]:
        """Transport, accommodation and so on of the same race, they stay when only the entry fee is cancelled."""
        if not self.is_entry or not self.origin_entry_id:
            return Transaction.objects.none()
        return Transaction.objects.filter(
            origin_entry=self.origin_entry_id, purpose=self.TransactionPurpose.ENTRY_OTHER
        )

    def get_snapshot(self) -> typing.Dict[str, str]:
        """The values for the history as they are shown, they must not change together with a period or a race."""
        return {
            "title": self.title,
            "amount": f"{self.amount:.2f}",
            "purpose": str(self.get_purpose_display()),
            "period": str(self.period) if self.period else "",
            "note": self.note,
        }

    def cancel(self, author: Account, reason: str) -> "TransactionChange":
        """
        The transaction moves to the history. It does not stay in this table with a flag, because every sum
        and the settlement of races, which looks for the transactions of an entry, would have to skip it.
        """
        with db_transaction.atomic():
            change = TransactionChange.objects.create(
                account=self.account,
                transaction_number=self.pk,
                transaction_created=self.created,
                change_type=TransactionChange.ChangeType.CANCEL,
                before=self.get_snapshot(),
                reason=reason,
                author=author,
                author_name=author.full_name,
            )
            self.delete()
        return change


class TransactionChange(BaseModel):
    """Who changed or cancelled a transaction by hand, when, and what it looked like before."""

    class ChangeType(models.TextChoices):
        UPDATE = "UPDATE", _("Úprava")
        CANCEL = "CANCEL", _("Storno")

    account = models.ForeignKey("account.Account", on_delete=models.CASCADE, related_name="transaction_changes")
    # Not a foreign key, a cancelled transaction does not exist any more
    transaction_number = models.PositiveIntegerField(db_index=True)
    transaction_created = models.DateTimeField()
    change_type = models.CharField(max_length=10, choices=ChangeType.choices)
    before = models.JSONField()
    after = models.JSONField(default=dict, blank=True)
    reason = models.TextField(blank=True, default="", verbose_name=_("Důvod"))
    author = models.ForeignKey(
        "account.Account", on_delete=models.SET_NULL, null=True, related_name="made_transaction_changes"
    )
    author_name = models.CharField(max_length=255)

    class Meta:
        ordering = ("-created", "-pk")

    def __str__(self):
        return f"{self.get_change_type_display()} {self.account} {self.before['title']} {self.before['amount']}"

    @classmethod
    def record_update(
        cls, transaction: Transaction, before: typing.Dict[str, str], author: Account
    ) -> typing.Optional["TransactionChange"]:
        after = transaction.get_snapshot()
        if after == before:
            return None
        return cls.objects.create(
            account=transaction.account,
            transaction_number=transaction.pk,
            transaction_created=transaction.created,
            change_type=cls.ChangeType.UPDATE,
            before=before,
            after=after,
            author=author,
            author_name=author.full_name,
        )

    @property
    def is_cancel(self) -> bool:
        return self.change_type == self.ChangeType.CANCEL

    @property
    def amount_before(self) -> Decimal:
        return Decimal(self.before["amount"])

    @property
    def amount_after(self) -> Decimal:
        return Decimal(self.after["amount"])

    @property
    def is_amount_changed(self) -> bool:
        return not self.is_cancel and self.before["amount"] != self.after["amount"]

    @property
    def text_changes(self) -> typing.List[dict]:
        """The changed values besides the amount."""
        if self.is_cancel:
            return []
        labels = (("purpose", _("Účel")), ("period", _("Období")), ("note", _("Poznámka")))
        return [
            {"label": label, "before": self.before[name], "after": self.after[name]}
            for name, label in labels if self.before[name] != self.after[name]
        ]


class MembershipEmail(BaseModel):
    """Automatic membership e-mail that has been sent, so that nobody gets it twice."""

    class Kind(models.TextChoices):
        REQUEST = "REQUEST", _("Výzva k platbě")
        REMINDER = "REMINDER", _("Připomínka")
        SECOND_HALF = "SECOND_HALF", _("2. pololetí")

    account = models.ForeignKey("account.Account", on_delete=models.CASCADE, related_name="membership_emails")
    year = models.PositiveSmallIntegerField()
    kind = models.CharField(max_length=20, choices=Kind.choices)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["account", "year", "kind"], name="unique_membership_email"),
        ]


class BankTransaction(BaseModel):
    class BankTransactionPurpose(models.TextChoices):
        CLUB_MEMBERSHIP = "CLUB_MEMBERSHIP", _("Oddílový příspěvek")
        DEBTS = "DEBTS", _("Dluhy")
        UNKNOWN = "UNKNOWN", _("Neznámý")

    remote_id = models.CharField(
        max_length=255, verbose_name=_("ID transakce"), unique=True, db_index=True
    )
    date = models.DateTimeField(verbose_name=_("Datum"))
    account = models.ForeignKey(
        "account.Account",
        on_delete=models.CASCADE,
        related_name="bank_transactions",
        null=True,
        blank=True,
    )
    amount = models.DecimalField(
        decimal_places=2, max_digits=9, verbose_name=_("Částka")
    )
    charged = models.BooleanField(default=False, verbose_name=_("Zúčtováno"))
    transaction_data = models.JSONField(verbose_name=_("Data transakce"))
    purpose = models.CharField(
        max_length=50,
        choices=BankTransactionPurpose.choices,
        default=BankTransactionPurpose.DEBTS,
        verbose_name=_("Účel transakce"),
    )
    sender_name = models.CharField(
        max_length=255, verbose_name=_("Jméno odesílatele"), blank=True, default=""
    )
    receiver_note = models.TextField(
        verbose_name=_("Poznámka pro příjemce"), blank=True, default=""
    )

    @property
    def is_assignable(self) -> bool:
        """Incoming payment that the import could not match to a member."""
        return self.account_id is None and self.amount > 0

    def assign_to_account(self, account: Account, purpose: str, period: typing.Optional[PaymentPeriod], author_name: str):
        """Does for one payment by hand what process_bank_transaction does for the matched ones."""
        is_membership = purpose == self.BankTransactionPurpose.CLUB_MEMBERSHIP
        self.account = account
        self.purpose = purpose
        self.charged = True
        self.save(update_fields=["account", "purpose", "charged", "modified"])

        transaction = account.transactions.create(
            amount=self.amount,
            purpose=Transaction.TransactionPurpose.CLUB_MEMBERSHIP if is_membership else Transaction.TransactionPurpose.DEBTS,
            period=period if is_membership else None,
            note="Importováno z IB, přiřazeno ručně.",
            author_name=author_name,
            origin_bank_transaction=self,
        )

        if is_membership:
            if not account.is_active:
                account.is_active = True
                account.save(update_fields=["is_active"])
            db_transaction.on_commit(account.finish_membership_payment)

        return transaction
