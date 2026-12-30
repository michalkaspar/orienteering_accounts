import uuid

from django.test import TestCase
from django.urls import reverse
from model_bakery import baker

from orienteering_accounts.account.models import Permission


class EventEditPermissionTestCase(TestCase):

    def setUp(self):
        self.event = baker.make('event.Event', handled=False, leader=None, organizer_1={'name': 'KOB'})
        self.url = reverse('events:detail', args=[self.event.pk])

    def _account_with_perms(self, *codes):
        role = baker.make('account.Role')
        for code in codes:
            role.permissions.add(Permission.objects.get_or_create(code=code, defaults={'name': code})[0])
        return baker.make('account.Account', role=role)

    def test_view_only_role_can_get_but_not_post(self):
        self.client.force_login(self._account_with_perms('view_event'))
        self.assertEqual(self.client.get(self.url).status_code, 200)
        response = self.client.post(self.url, {'handled': 'on'})
        self.assertEqual(response.status_code, 403)
        self.event.refresh_from_db()
        self.assertFalse(self.event.handled)

    def test_view_only_role_cannot_assign_leader(self):
        leader = baker.make('account.Account')
        self.client.force_login(self._account_with_perms('view_event'))
        response = self.client.post(self.url, {'handled': 'on', 'leader': leader.pk})
        self.assertEqual(response.status_code, 403)
        self.event.refresh_from_db()
        self.assertIsNone(self.event.leader)

    def test_edit_role_can_post(self):
        self.client.force_login(self._account_with_perms('view_event', 'edit_event'))
        response = self.client.post(self.url, {'handled': 'on'})
        self.assertRedirects(response, reverse('events:list'), fetch_redirect_response=False)
        self.event.refresh_from_db()
        self.assertTrue(self.event.handled)

    def test_leader_key_is_shown_only_to_edit_role(self):
        leader = baker.make('account.Account', leader_key=uuid.uuid4())
        self.event.leader = leader
        self.event.save()
        self.client.force_login(self._account_with_perms('view_event'))
        self.assertNotContains(self.client.get(self.url), str(leader.leader_key))
        self.client.force_login(self._account_with_perms('view_event', 'edit_event'))
        self.assertContains(self.client.get(self.url), str(leader.leader_key))
