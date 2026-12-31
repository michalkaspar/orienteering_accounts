import uuid
from datetime import date
from unittest import mock

from django.core import mail
from django.test import TestCase
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.account.models import Account
from orienteering_accounts.entry.models import Entry
from orienteering_accounts.event.models import Event
from orienteering_accounts.transport.models import Ride, Vehicle


class TransportTestCase(TestCase):

    def setUp(self):
        self.leader = self.make_account('Jana', 'Vedoucí', 'jana@example.com', leader_key=uuid.uuid4())
        self.event = baker.make(
            Event, name='Oblastní žebříček', date=date(2027, 5, 8), leader=self.leader, discipline={'oris_id': 2}, level={'oris_id': 4},
            additional_services={}, links={},
        )
        self.url = reverse('transport:race', args=[self.event.pk, self.leader.leader_key])
        self.driver = self.enter('Petr', 'Řidič', 'rodina@example.com', 'AUTO +3')
        self.child = self.enter('Adam', 'Řidič', 'Rodina@example.com', 'bus ano')
        self.other = self.enter('Eva', 'Nová', None, 'bus ano')
        self.own = self.enter('Karel', 'Sám', 'karel@example.com', 'bus ne')

    @staticmethod
    def make_account(first_name, last_name, email, **kwargs):
        with mock.patch.object(Account, 'update_google_workspace_emails'):
            return baker.make(Account, first_name=first_name, last_name=last_name, email=email, born_year=80, **kwargs)

    def enter(self, first_name, last_name, email, note):
        return baker.make(
            Entry, event=self.event, account=self.make_account(first_name, last_name, email), oris_club_note=note,
            category_name='H21', additional_services=[],
        )

    def post(self, *vehicles, rides=None, saved=0, **data):
        data.update({'vehicles-TOTAL_FORMS': len(vehicles), 'vehicles-INITIAL_FORMS': saved})
        for i, vehicle in enumerate(vehicles):
            for name, value in {'name': 'Auto', 'driver': '', 'seats': 4, 'departure': '', 'guests': '', 'kind': 'car', **vehicle}.items():
                data[f'vehicles-{i}-{name}'] = value
        for entry, choice in (rides or {}).items():
            data[f'ride__{entry.pk}'] = choice
        return self.client.post(self.url, data)

    def get_choices(self):
        form = self.client.get(self.url).context['form']
        return {person.source: person.choice for person in form.people}, form

    def test_only_with_the_key_of_the_leader(self):
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.client.get(reverse('transport:race', args=[self.event.pk, uuid.uuid4()])).status_code, 404)

    def test_prefilled_from_the_notes(self):
        choices, form = self.get_choices()
        self.assertTrue(form.is_prefilled)
        self.assertEqual([(f['name'].value(), f['driver'].value(), f['seats'].value()) for f in form.vehicles], [('Auto Řidič', self.driver.pk, 4)])
        self.assertEqual(choices, {self.driver: 'vehicles-0', self.child: '', self.other: '', self.own: 'own'})
        self.assertFalse(Vehicle.objects.exists())

    def test_saved_cars_are_shown_again(self):
        response = self.post(
            {'name': 'Auto Řidič', 'driver': self.driver.pk, 'departure': 'pátek 15:15'}, {'name': 'Dodávka', 'seats': 9},
            rides={self.driver: '', self.child: 'vehicles-0', self.other: 'vehicles-1', self.own: 'own'},
        )
        self.assertEqual(response.status_code, 302)
        car, van = Vehicle.objects.order_by('pk')
        self.assertEqual(car.crew_names, ['Petr Řidič', 'Adam Řidič'])  # the driver always sits in the car
        self.assertEqual(van.crew_names, ['Eva Nová'])
        self.assertEqual(len(mail.outbox), 0)

        choices, form = self.get_choices()
        self.assertFalse(form.is_prefilled)
        self.assertEqual(choices, {self.driver: 'vehicles-0', self.child: 'vehicles-0', self.other: 'vehicles-1', self.own: 'own'})

        # The decision of the leader is stronger than the note
        self.post({'id': car.pk, 'driver': self.driver.pk}, {'id': van.pk, 'DELETE': 'on'}, saved=2, rides={
            self.child: 'vehicles-0', self.other: 'vehicles-1', self.own: '',
        })
        self.assertEqual(self.get_choices()[0], {self.driver: 'vehicles-0', self.child: 'vehicles-0', self.other: '', self.own: ''})
        self.assertEqual(Vehicle.objects.get(), car)

    def test_mistake_keeps_what_was_filled_in(self):
        response = self.post({'name': '', 'departure': '8:00'}, rides={self.child: 'vehicles-0'})
        self.assertEqual(response.status_code, 200)
        form = response.context['form']
        self.assertEqual({p.source: p.choice for p in form.people}[self.child], 'vehicles-0')
        self.assertFalse(Vehicle.objects.exists() or Ride.objects.exists())

    def test_entry_of_another_race_cannot_drive(self):
        stranger = baker.make(Entry, account=self.leader, event=baker.make(Event, additional_services={}, links={}), additional_services=[])
        self.assertEqual(self.post({'driver': stranger.pk}).status_code, 200)
        self.assertFalse(Vehicle.objects.exists())

    def test_cancelled_entry_leaves_the_car(self):
        self.post({'driver': self.driver.pk}, rides={self.child: 'vehicles-0'})
        self.driver.delete()
        car = Vehicle.objects.get()
        self.assertIsNone(car.driver)
        self.assertEqual(car.crew_names, ['Adam Řidič'])

    def test_one_email_for_a_family_in_a_car(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'Auto Řidič')
        self.post(
            {'name': 'Auto <Řidič>', 'driver': self.driver.pk, 'departure': 'sobota 7:00, Louky', 'guests': 'Babička, '},
            rides={self.child: 'vehicles-0', self.other: 'vehicles-0', self.own: 'own'}, send='1',
        )
        message = mail.outbox[0]
        self.assertEqual([m.to for m in mail.outbox], [['rodina@example.com']])
        for text in ('Auto <Řidič>', 'sobota 7:00, Louky', '- Babička', '- Eva Nová', 'jana@example.com'):
            self.assertIn(text, message.body)
        self.assertIn('Auto &lt;Řidič&gt;', message.alternatives[0][0])
        self.assertNotIn('Karel', message.body)
        self.assertContains(self.client.get(self.url), 'E-mail nemá: Eva Nová')

    def test_bills_know_who_went_by_car(self):
        self.post({'driver': self.driver.pk}, rides={self.child: 'vehicles-0'})
        client = 'orienteering_accounts.oris.client.ORISClient.'
        with mock.patch(client + 'get_event_results', return_value={}), mock.patch(client + 'get_registered_users', return_value=[]), \
                mock.patch(client + 'get_club_event_balance', return_value=None):
            response = self.client.get(reverse('events:bills', args=[self.event.pk, self.leader.leader_key]) + '?without_results')
        content = response.content.decode()
        riders = content.split('data-riders="')[1].split('"')[0].split()
        self.assertEqual(set(riders), {str(self.driver.pk), str(self.child.pk)})

    def test_bus_has_no_driver_from_the_club(self):
        self.post(
            {'kind': 'bus', 'name': 'Autobus', 'seats': 49, 'driver': self.driver.pk, 'departure': '7:00 Vodárna, 7:15 Louky'},
            rides={self.driver: 'vehicles-0', self.child: 'vehicles-0'}, send='1',
        )
        bus = Vehicle.objects.get()
        self.assertIsNone(bus.driver)
        self.assertEqual(bus.crew_names, ['Adam Řidič', 'Petr Řidič'])
        self.assertIn('7:00 Vodárna, 7:15 Louky', mail.outbox[0].body)
        self.assertNotIn('Řidič:', mail.outbox[0].body)
