from django.db import models
from django.utils.translation import gettext_lazy as _

from orienteering_accounts.account.models import Account
from orienteering_accounts.core.models import BaseModel
from orienteering_accounts.oris import choices as oris_choices


class Section(models.IntegerChoices):
    """Sections of ČSOS a member can be registered in, with the numbers of the sports in ORIS."""
    OB = oris_choices.SPORT_OB, 'OB'
    MTBO = oris_choices.SPORT_MTBO, 'MTBO'
    LOB = oris_choices.SPORT_LOB, 'LOB'
    TRAIL = oris_choices.SPORT_TRAIL, 'Trail-O'


class SectionChoice(BaseModel):
    """
    The sections the member wants to be registered in that year. While there is none, the IS expects the same
    sections as last year. An empty list means a member without a registration.
    """

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name='section_choices')
    year = models.PositiveSmallIntegerField(verbose_name=_('Rok'))
    sections = models.JSONField(default=list, blank=True)
    chosen_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, related_name='+')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['account', 'year'], name='section_choice_once_a_year')]

    def __str__(self):
        return f'{self.account} {self.year}'
