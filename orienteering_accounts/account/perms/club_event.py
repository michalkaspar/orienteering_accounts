from orienteering_accounts.account.choices import *


def create_club_event(account):
    return account.ifperm(PERMISSION_CREATE_CLUB_EVENT)


def manage_all_club_events(account):
    return account.ifperm(PERMISSION_MANAGE_ALL_CLUB_EVENTS)


# The leader manages an own event without any permission, see ClubEvent.is_managed_by
club_event_create_perms = [create_club_event, manage_all_club_events]
club_event_manage_all_perms = [manage_all_club_events]
