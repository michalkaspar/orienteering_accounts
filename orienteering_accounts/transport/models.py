import typing

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _

from orienteering_accounts.core.models import BaseModel


class Vehicle(BaseModel):
    """Car, van or bus going to a race from ORIS or to an event of the club. The leader decides who goes in it."""

    class Kind(models.TextChoices):
        CAR = 'car', _('Auto')
        VAN = 'van', _('Dodávka')
        BUS = 'bus', _('Autobus')

    DEFAULT_SEATS = {Kind.CAR: 5, Kind.VAN: 9, Kind.BUS: 49}

    event = models.ForeignKey('event.Event', on_delete=models.CASCADE, null=True, related_name='vehicles')
    club_event = models.ForeignKey('club_events.ClubEvent', on_delete=models.CASCADE, null=True, related_name='vehicles')
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.CAR)
    name = models.CharField(max_length=100, verbose_name=_('Název'))
    # Including the driver, who comes with the bus and is not counted there
    seats = models.PositiveSmallIntegerField(
        default=5, validators=[MinValueValidator(1), MaxValueValidator(100)], verbose_name=_('Míst')
    )
    departure = models.CharField(max_length=500, blank=True, verbose_name=_('Odjezd a zastávky'))
    guests = models.CharField(max_length=500, blank=True, verbose_name=_('Další lidé bez přihlášky'))
    # The members see their vehicle since the leader sent it to them for the first time
    is_announced = models.BooleanField(default=False)

    class Meta:
        ordering = ('pk',)
        constraints = [models.CheckConstraint(
            check=Q(event__isnull=False, club_event__isnull=True) | Q(event__isnull=True, club_event__isnull=False),
            name='vehicle_goes_to_one_event',
        )]

    def __str__(self):
        return self.name

    @property
    def is_bus(self) -> bool:
        return self.kind == self.Kind.BUS

    @property
    def guest_names(self) -> typing.List[str]:
        return [name.strip() for name in self.guests.split(',') if name.strip()]

    @cached_property
    def crew(self) -> typing.List['Ride']:
        """The driver first."""
        rides = self.rides.select_related('entry__account', 'signup__account')
        return sorted(rides, key=lambda ride: (not ride.is_driver, *ride.sorting_key))

    @property
    def driver(self) -> typing.Optional['Ride']:
        return next((ride for ride in self.crew if ride.is_driver), None)

    @property
    def crew_names(self) -> typing.List[str]:
        return [ride.name for ride in self.crew] + self.guest_names


class Ride(BaseModel):
    """How one person gets there. Without a vehicle and without own transport it is not decided yet."""

    entry = models.OneToOneField('entry.Entry', on_delete=models.CASCADE, null=True, related_name='ride')
    signup = models.OneToOneField('club_events.Signup', on_delete=models.CASCADE, null=True, related_name='ride')
    vehicle = models.ForeignKey(Vehicle, on_delete=models.SET_NULL, null=True, blank=True, related_name='rides')
    is_driver = models.BooleanField(default=False)
    is_own_transport = models.BooleanField(default=False)

    class Meta:
        constraints = [models.CheckConstraint(
            check=Q(entry__isnull=False, signup__isnull=True) | Q(entry__isnull=True, signup__isnull=False),
            name='ride_of_one_person',
        )]

    def __str__(self):
        return f'{self.name}: {self.vehicle or "-"}'

    @property
    def account(self):
        """Guests of an event of the club have none."""
        return (self.entry or self.signup).account

    @property
    def name(self) -> str:
        return self.account.full_name if self.account else self.signup.name

    @property
    def sorting_key(self) -> tuple:
        return (self.account.last_name, self.account.first_name) if self.account else self.signup.sorting_key
