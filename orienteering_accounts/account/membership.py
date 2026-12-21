"""Yearly membership cycle: payment periods, season settings and e-mails. Runs once a day."""

import logging
import typing
from collections import defaultdict
from datetime import date, timedelta

from django.conf import settings
from django.db import transaction
from django.template.loader import render_to_string

from orienteering_accounts.account.models import Account, MembershipEmail, MembershipSeason, PaymentPeriod
from orienteering_accounts.core.utils import emails as email_utils

logger = logging.getLogger(__name__)

REMINDER_DAYS_BEFORE_DEADLINE = 7
SECOND_HALF_EMAIL_FROM = (7, 1)  # the first half ends on 31 July
SECOND_HALF_EMAIL_TO = (7, 31)


def get_due_emails(season: MembershipSeason, today: date) -> typing.List[typing.Tuple[Account, str]]:
    """Who should get which e-mail today."""
    Kind = MembershipEmail.Kind
    sent = defaultdict(dict)
    for email in MembershipEmail.objects.filter(year=season.year):
        sent[email.account_id][email.kind] = email.created.date()

    due = []
    for account in Account.objects.order_by("last_name", "first_name"):
        if account.skip_emails or not account.email:
            continue
        if season.small_child_fee is None and account.get_age_in(season.year) < season.full_fee_from_age:
            continue

        account_sent = sent[account.pk]

        if not account.has_membership_payment(season.year):
            if not season.emails_from <= today <= season.payment_deadline:
                continue
            if Kind.REQUEST not in account_sent:
                due.append((account, Kind.REQUEST))
            elif (
                Kind.REMINDER not in account_sent
                and today >= season.payment_deadline - timedelta(days=REMINDER_DAYS_BEFORE_DEADLINE)
                and account_sent[Kind.REQUEST] <= today - timedelta(days=REMINDER_DAYS_BEFORE_DEADLINE)
            ):
                due.append((account, Kind.REMINDER))
        elif (
            season.half_fee
            and date(season.year, *SECOND_HALF_EMAIL_FROM) <= today <= date(season.year, *SECOND_HALF_EMAIL_TO)
            and Kind.SECOND_HALF not in account_sent
            and account.owes_second_half(season.year)
        ):
            due.append((account, Kind.SECOND_HALF))

    return due


def send_email(account: Account, kind: str, season: MembershipSeason):
    # The record and the e-mail go together: a failed e-mail is tried again the next day
    with transaction.atomic():
        MembershipEmail.objects.create(account=account, year=season.year, kind=kind)
        if kind == MembershipEmail.Kind.SECOND_HALF:
            account.send_rest_payment_info_email()
        else:
            account.send_payment_info_email(season, is_reminder=kind == MembershipEmail.Kind.REMINDER)


def process_club_membership(dry_run: bool = False) -> typing.List[typing.Tuple[Account, str]]:
    """Safe to run repeatedly. A dry run changes nothing and returns what would be sent."""
    today = date.today()

    if dry_run:
        season = MembershipSeason.objects.filter(year=today.year).first()
        return get_due_emails(season, today) if season else []

    for period in PaymentPeriod.ensure_for_year(today.year):
        logger.info(f"Payment period {period} created")

    season, created = MembershipSeason.ensure_for_year(today.year)
    if created:
        email_utils.send_email(
            recipient_list=settings.ACCOUNT_CREATED_EMAILS_SEND_TO,
            subject=f"IS: zkontrolujte příspěvky na rok {season.year}",
            html_content=render_to_string(
                "emails/membership_season_created.html", {"season": season, "domain": settings.PROJECT_DOMAIN}
            ),
        )

    if not season.emails_enabled:
        return []

    sent = []
    for account, kind in get_due_emails(season, today):
        try:
            send_email(account, kind, season)
            sent.append((account, kind))
        except Exception:
            logger.exception(f"Membership e-mail {kind} to {account} failed")

    logger.info(f"Membership e-mails sent: {len(sent)}")
    return sent
