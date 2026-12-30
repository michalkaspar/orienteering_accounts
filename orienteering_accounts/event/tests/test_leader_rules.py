import uuid
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from model_bakery import baker

from orienteering_accounts.account.models import Account
from orienteering_accounts.event.models import Event, EventLeaderRule


class LeaderRulesTestCase(TestCase):

    def setUp(self):
        self.regional, self.moravian, self.everything = (
            baker.make(Account, email=f'{name}@example.cz', email2='') for name in ('oz', 'zb', 'rest')
        )
        self.rules = list(EventLeaderRule.objects.all())
        for rule, leader in zip(self.rules, (self.regional, self.moravian, self.everything)):
            rule.leader = leader
            rule.save()
        self.admin = baker.make(Account, is_superuser=True, key=uuid.uuid4())
        self.url = reverse('events:leader_rules')

    def _event(self, level=6, region='ČR', days=30, **kwargs):
        return baker.make(Event, **{
            'level': {'oris_id': level, 'name': 'X'}, 'region': region, 'handled': True,
            'date': timezone.localdate() + timedelta(days=days), **kwargs,
        })

    def _data(self, rows, initial, **extra):
        data = {'form-TOTAL_FORMS': len(rows), 'form-INITIAL_FORMS': initial}
        for i, row in enumerate(rows):
            data.update({f'form-{i}-{name}': value for name, value in row.items()})
        return {**data, **extra}

    def test_prepared_rules(self):
        for level, region, leader in (
            (4, 'VA', self.regional), (4, 'JM, VA', self.regional), (4, 'JM', self.everything), (13, 'VA', self.everything),
            (3, 'M', self.moravian), (3, 'M, MSK', self.moravian), (3, 'Č', self.everything), (8, 'ČR, M', self.everything),
            (3, 'MSK', self.everything), (1, 'ČR', self.everything),
        ):
            with self.subTest(level=level, region=region):
                event = self._event(level, region)
                self.assertTrue(event.assign_leader_by_rules())
                event.refresh_from_db()
                self.assertEqual(event.leader, leader)
                self.assertIsNotNone(event.leader.leader_key)

    def test_leader_gets_one_email(self):
        with self.captureOnCommitCallbacks(execute=True):
            self._event(4, 'VA').assign_leader_by_rules()
        self.assertEqual([message.to for message in mail.outbox], [['oz@example.cz']])

    def test_failed_email_does_not_stop_the_import(self):
        event = self._event(4, 'VA')
        with mock.patch.object(Event, 'send_leader_assigned_email', side_effect=OSError):
            with self.captureOnCommitCallbacks(execute=True):
                self.assertTrue(event.assign_leader_by_rules())

    def test_chosen_leader_is_kept(self):
        event = self._event(4, 'VA', leader=self.everything)
        self.assertFalse(event.assign_leader_by_rules())
        self.assertEqual(event.leader, self.everything)

    def test_rule_without_leader_or_with_a_former_member_assigns_nobody(self):
        self.regional.is_active = False
        self.regional.save()
        EventLeaderRule.objects.filter(pk=self.rules[1].pk).update(leader=None)
        self.assertFalse(self._event(4, 'VA').assign_leader_by_rules())
        self.assertFalse(self._event(3, 'M').assign_leader_by_rules())

    def test_page_is_only_for_those_who_edit_events(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(baker.make(Account, key=uuid.uuid4()))
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_rules_can_be_changed_moved_added_and_removed(self):
        self.client.force_login(self.admin)
        first, second, last = self.rules
        response = self.client.post(self.url, self._data([
            {'id': first.pk, 'position': 3, 'level': 4, 'region': 'VA', 'leader': self.moravian.pk},
            {'id': second.pk, 'position': 1, 'level': 3, 'region': 'M', 'leader': self.moravian.pk, 'DELETE': 'on'},
            {'id': last.pk, 'position': 4, 'level': '', 'region': '', 'leader': ''},
            {'id': '', 'position': 2, 'level': 8, 'region': '', 'leader': self.regional.pk},
        ], initial=3))
        self.assertRedirects(response, self.url)
        self.assertEqual(
            list(EventLeaderRule.objects.values_list('level', 'region', 'leader')),
            [(8, '', self.regional.pk), (4, 'VA', self.moravian.pk), (None, '', None)],
        )

    def test_rules_can_be_applied_to_upcoming_events_without_leader(self):
        events = [
            self._event(4, 'VA'), self._event(3, 'M', leader=self.everything), self._event(days=-1),
            self._event(handled=False), self._event(cancelled=True),
        ]
        self.client.force_login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.url, {'apply': '1'})
        self.assertEqual(
            [Event.objects.get(pk=event.pk).leader for event in events], [self.regional, self.everything, None, None, None]
        )
        self.assertEqual(len(mail.outbox), 1)

    def test_leader_is_assigned_when_the_event_starts_to_be_handled_by_hand(self):
        event = self._event(4, 'VA', handled=False)
        self.client.force_login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('events:detail', args=[event.pk]), {'handled': 'on', 'leader': ''})
        event.refresh_from_db()
        self.assertEqual(event.leader, self.regional)
        self.assertEqual(len(mail.outbox), 1)
