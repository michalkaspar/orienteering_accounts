from django import forms

from orienteering_accounts.sections.models import Section, SectionChoice
from orienteering_accounts.sections.plan import SectionPlan


class SectionForm(forms.Form):
    sections = forms.TypedMultipleChoiceField(coerce=int, choices=Section.choices, required=False)

    def __init__(self, plan: SectionPlan, data=None):
        super().__init__(data, prefix=f'account-{plan.account.pk}')
        self.plan = plan
        chosen = self['sections'].value() if self.is_bound else [section.value for section in plan.sections]
        chosen = {str(section) for section in chosen or []}
        self.options = [
            {
                'section': section, 'fee': plan.get_extra_fee(section), 'is_registered': section in plan.registered,
                'is_checked': str(section.value) in chosen or section in plan.registered,
            } for section in Section
        ]

    def save(self, chosen_by):
        # Disabled boxes are not sent
        chosen = {*self.cleaned_data['sections'], *self.plan.registered}
        SectionChoice.objects.update_or_create(account=self.plan.account, year=self.plan.year, defaults={
            'sections': [section.value for section in Section if section in chosen], 'chosen_by': chosen_by,
        })
