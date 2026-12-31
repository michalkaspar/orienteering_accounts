from django.contrib import messages
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.utils.translation import gettext as _
from django.views import View

from orienteering_accounts.club_events.views import LeaderMixin
from orienteering_accounts.event.views import get_event_for_leader_key
from orienteering_accounts.transport.emails import send_vehicles
from orienteering_accounts.transport.forms import OWN_TRANSPORT, TransportForm
from orienteering_accounts.transport.models import Vehicle
from orienteering_accounts.transport.trips import Trip, get_club_trip, get_race_trip


class TransportView(View):
    """The leader puts people into vehicles."""

    def get_trip(self) -> Trip:
        raise NotImplementedError()

    def _render(self, form: TransportForm):
        return render(self.request, 'transport/transport.html', {
            'trip': form.trip, 'form': form, 'own_transport': OWN_TRANSPORT,
            'kinds': [(kind, kind.label, Vehicle.DEFAULT_SEATS[kind]) for kind in Vehicle.Kind],
        })

    def get(self, request, *args, **kwargs):
        return self._render(TransportForm(self.get_trip()))

    def post(self, request, *args, **kwargs):
        form = TransportForm(self.get_trip(), request.POST)
        if not form.is_valid():
            return self._render(form)
        form.save()

        if 'send' not in request.POST:
            messages.success(request, _('Doprava je uložená, e-mail nikomu neodešel.'))
        else:
            sent, without_email, failed = send_vehicles(form.trip)
            messages.success(request, _('Doprava je uložená, odeslané e-maily: %(count)s.') % {'count': sent})
            if without_email:
                messages.warning(request, _('E-mail nemá: %(names)s. Dej jim vědět jinak.') % {'names': ', '.join(without_email)})
            if failed:
                messages.error(request, _('E-mail se nepodařilo odeslat: %(names)s.') % {'names': ', '.join(failed)})
        return HttpResponseRedirect(request.get_full_path())


class RaceTransport(TransportView):
    """Opened by the same key as the entries and the bills."""

    def get_trip(self):
        return get_race_trip(get_event_for_leader_key(self.kwargs['pk'], self.kwargs['key']))


class ClubEventTransport(LeaderMixin, TransportView):

    def get_trip(self):
        return get_club_trip(self.club_event)
