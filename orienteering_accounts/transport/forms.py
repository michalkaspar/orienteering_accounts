import typing

from django import forms
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from orienteering_accounts.transport.models import Ride, Vehicle
from orienteering_accounts.transport.notes import VAN_SEATS
from orienteering_accounts.transport.trips import Person, Trip

OWN_TRANSPORT = 'own'


class VehicleForm(forms.ModelForm):
    driver = forms.TypedChoiceField(coerce=int, empty_value=None, required=False, label=_('Řidič'))

    class Meta:
        model = Vehicle
        fields = ('kind', 'name', 'driver', 'seats', 'departure', 'guests')
        widgets = {'kind': forms.HiddenInput}

    def __init__(self, *args, people: typing.List[Person], **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['driver'].choices = [('', _('Zatím nikdo'))] + [(person.pk, person.name) for person in people]
        for field in self.fields.values():
            field.widget.attrs['class'] = 'form-select' if isinstance(field.widget, forms.Select) else 'form-control'
        self.fields['departure'].widget.attrs['placeholder'] = _('pátek 15:15 Vodárna, 15:30 Louky')
        self.fields['guests'].widget.attrs['placeholder'] = _('jména oddělená čárkou')

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('kind') == Vehicle.Kind.BUS:
            cleaned_data['driver'] = None
        return cleaned_data


VehicleFormSet = forms.modelformset_factory(Vehicle, form=VehicleForm, extra=0, can_delete=True)


class TransportForm:
    """The vehicles of a race or of an event of the club and who goes in them."""

    def __init__(self, trip: Trip, data=None):
        self.trip = trip
        self.data = data
        self.people = trip.people
        self.is_prefilled = data is None and not trip.is_planned
        proposals = self._get_proposed_vehicles() if self.is_prefilled else []

        self.vehicles = VehicleFormSet(
            data, prefix='vehicles', form_kwargs={'people': self.people}, queryset=trip.vehicles, initial=proposals,
        )
        self.vehicles.extra = len(proposals)
        self._choose(proposals)

    def _get_proposed_vehicles(self) -> typing.List[dict]:
        proposals = []
        for person in self.people:
            if person.note.can_drive:
                kind = Vehicle.Kind.VAN if person.note.seats >= VAN_SEATS else Vehicle.Kind.CAR
                proposals.append({
                    'kind': kind, 'name': f'{kind.label} {person.last_name}', 'driver': person.pk, 'seats': person.note.seats,
                })
        return proposals

    def _choose(self, proposals: typing.List[dict]):
        prefixes = {form.instance.pk: form.prefix for form in self.vehicles.initial_forms}
        driven = {proposal['driver']: self.vehicles.add_prefix(i) for i, proposal in enumerate(proposals)}
        drivers = {}
        for person in self.people:
            ride = person.ride
            if self.data is not None:
                person.choice = self.data.get(person.field_name, '')
            elif person.pk in driven:
                person.choice = driven[person.pk]
            elif ride:
                person.choice = OWN_TRANSPORT if ride.is_own_transport else prefixes.get(ride.vehicle_id, '')
                if ride.is_driver:
                    drivers[ride.vehicle_id] = person.pk
            elif person.note.wants_transport is False:
                person.choice = OWN_TRANSPORT
        for form in self.vehicles.initial_forms:
            form.initial['driver'] = drivers.get(form.instance.pk)

    def is_valid(self) -> bool:
        return self.vehicles.is_valid()

    @transaction.atomic
    def save(self):
        for form in self.vehicles.forms:
            for field, owner in self.trip.owner.items():
                setattr(form.instance, field, owner)
        self.vehicles.save()

        saved = [
            form for form in self.vehicles.forms if form.instance.pk and not form.cleaned_data.get('DELETE')
        ]
        vehicles = {form.prefix: form.instance for form in saved}
        driven = {form.cleaned_data['driver']: form.instance for form in saved if form.cleaned_data.get('driver')}
        for person in self.people:
            # The driver belongs to the vehicle whatever is chosen in the list of people
            vehicle = driven.get(person.pk) or vehicles.get(person.choice)
            Ride.objects.update_or_create(**{self.trip.person_field: person.source}, defaults={
                'vehicle': vehicle, 'is_driver': person.pk in driven,
                'is_own_transport': not vehicle and person.choice == OWN_TRANSPORT,
            })
