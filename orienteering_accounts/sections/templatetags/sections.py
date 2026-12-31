from django import template
from django.conf import settings
from django.urls import reverse

from orienteering_accounts.sections.models import Section
from orienteering_accounts.sections.plan import SectionPlan, get_plans

register = template.Library()


@register.simple_tag
def section_plan(account, season):
    """For the payment e-mail. None when ORIS does not answer, the e-mail then goes without the sections."""
    if not account.pk:
        # A made-up member of the preview
        return SectionPlan(account=account, year=season.year, season=season, last_year=[Section.OB])
    (plan,), available = get_plans([account], season.year)
    return plan if available or plan.is_chosen else None


@register.simple_tag
def my_sections_url():
    return f'https://{settings.PROJECT_DOMAIN}{reverse("sections:mine")}'
