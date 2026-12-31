from datetime import date
from unittest import mock

from django.core import mail
from django.urls import reverse
from freezegun import freeze_time

from orienteering_accounts.club_events.questions import DRIVER, TRANSPORT
from orienteering_accounts.club_events.tests.test_club_events import ClubEventsTestCase, make_account
from orienteering_accounts.transport.models import Vehicle

WITH_CLUB, _driver, OWN = TRANSPORT


@freeze_time('2027-04-12 10:00:00')
class ClubEventTransportTestCase(ClubEventsTestCase):

    def setUp(self):
        self.event = self.make_event({'transport': TRANSPORT})
        self.driver = self.event.signups.create(account=self.parent, answers={'transport': DRIVER}, seats=3)
        self.rider = self.event.signups.create(account=self.child, answers={'transport': WITH_CLUB})
        self.own = self.event.signups.create(account=self.partner, answers={'transport': OWN})
        self.guest = self.event.signups.create(guest_name='Host Cizí', guest_club='XYZ', guest_birthday=date(1990, 1, 1), note='můžu vzít auto')
        self.page = reverse('transport:club_event', args=[self.event.pk])
        self.client.force_login(self.leader)

    def save(self, **data):
        return self.client.post(self.page, {
            'vehicles-TOTAL_FORMS': 1, 'vehicles-INITIAL_FORMS': 0, 'vehicles-0-kind': 'car', 'vehicles-0-name': 'Auto Vzor',
            'vehicles-0-driver': self.driver.pk, 'vehicles-0-seats': 4, 'vehicles-0-departure': 'sobota 7:00', 'vehicles-0-guests': '',
            f'ride__{self.rider.pk}': 'vehicles-0', f'ride__{self.guest.pk}': 'vehicles-0', f'ride__{self.own.pk}': 'own', **data,
        })

    def test_only_for_the_leader(self):
        for account, status in ((self.leader, 200), (self.committee, 200), (self.other_leader, 403), (self.parent, 403)):
            self.client.force_login(account)
            self.assertEqual(self.client.get(self.page).status_code, status)
        self.assertEqual(self.save().status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.page).status_code, 302)
        self.assertFalse(Vehicle.objects.exists())

    def test_prefilled_from_the_answers(self):
        form = self.client.get(self.page).context['form']
        self.assertEqual(
            [(f['name'].value(), f['driver'].value(), f['seats'].value()) for f in form.vehicles],
            [('Auto Cizí', self.guest.pk, 5), ('Auto Vzor', self.driver.pk, 4)])
        people = {person.source: person for person in form.people}
        self.assertEqual((people[self.rider].choice, people[self.rider].note.wants_transport), ('', True))
        self.assertEqual(people[self.own].choice, 'own')

    def test_member_sees_the_vehicle_once_it_is_sent(self):
        member_page = self.url('detail', self.event)
        self.save()
        self.client.force_login(self.parent)
        self.assertNotContains(self.client.get(member_page), 'Auto Vzor')

        self.client.force_login(self.leader)
        vehicle = Vehicle.objects.get()
        self.save(send='1', **{'vehicles-INITIAL_FORMS': 1, 'vehicles-0-id': vehicle.pk})
        self.assertEqual([message.to for message in mail.outbox], [['vzorovi@example.cz']])
        self.assertContains(self.client.get(self.page), 'E-mail nemá: Host Cizí')

        self.client.force_login(self.parent)
        self.assertContains(self.client.get(member_page), 'odjezd sobota 7:00', count=2)  # the parent and the child
        self.client.force_login(make_account(9001, 'Cizí', 'Člen'))
        self.assertNotContains(self.client.get(member_page), 'Auto Vzor')

    def test_leader_learns_that_the_sending_failed(self):
        with mock.patch('orienteering_accounts.transport.emails.email_utils.send_email', side_effect=OSError):
            self.save(send='1')
        self.assertContains(self.client.get(self.page), 'E-mail se nepodařilo odeslat: Petr Vzor.')

    def test_vehicle_of_another_event_stays_untouched(self):
        self.save()
        vehicle = Vehicle.objects.get()
        other = self.make_event({'transport': TRANSPORT})
        self.page = reverse('transport:club_event', args=[other.pk])
        self.save(**{'vehicles-INITIAL_FORMS': 1, 'vehicles-0-id': vehicle.pk, 'vehicles-0-driver': '', 'vehicles-0-name': 'X'})
        vehicle.refresh_from_db()
        self.assertEqual((vehicle.name, vehicle.club_event), ('Auto Vzor', self.event))

    def test_link_only_when_the_event_asks_about_transport(self):
        self.assertContains(self.client.get(self.url('manage', self.event)), self.page)
        other = self.make_event({'food': ['oběd']})
        self.assertNotContains(self.client.get(self.url('manage', other)), 'transport/club-event')

    def test_withdrawn_driver_leaves_the_vehicle(self):
        self.save()
        self.driver.delete()
        vehicle = Vehicle.objects.get()
        self.assertIsNone(vehicle.driver)
        self.assertEqual(vehicle.crew_names, ['Host Cizí', 'Eliška Vzorová'])
