import typing

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from orienteering_accounts.account.models import Account
from orienteering_accounts.club_events.models import ClubEvent, Question, RelayLeg, Signup
from orienteering_accounts.club_events.questions import DEFAULT_QUESTIONS, DRIVER, MAX_OPTION_LENGTH, MAX_OPTIONS, \
    EventKind, QuestionKind, get_default_options, split_options
from orienteering_accounts.event.models import Event

DATE_FORMAT = '%Y-%m-%d'
DATETIME_FORMAT = '%Y-%m-%dT%H:%M'


def date_input():
    return forms.DateInput(format=DATE_FORMAT, attrs={'type': 'date'})


class RaceField(forms.ModelChoiceField):
    def label_from_instance(self, race):
        return f'{race.name}, {race.date.day}. {race.date.month}. {race.date.year}'


class ClubEventForm(forms.ModelForm):
    race = RaceField(queryset=Event.objects.none(), required=False, label=_('Závod z ORISu'))

    class Meta:
        model = ClubEvent
        fields = ['kind', 'race', 'own_name', 'date_from', 'date_to', 'time_from', 'own_place', 'legs', 'info',
                  'deadline', 'leader']
        widgets = {
            'kind': forms.RadioSelect,
            'date_from': date_input(),
            'date_to': date_input(),
            'time_from': forms.TimeInput(format='%H:%M', attrs={'type': 'time'}),
            'info': forms.Textarea(attrs={'rows': 3}),
            'deadline': forms.DateTimeInput(format=DATETIME_FORMAT, attrs={'type': 'datetime-local'}),
            'legs': forms.NumberInput(attrs={'min': 2, 'max': 10}),
        }

    OWN_FIELDS = ['own_name', 'date_from', 'own_place']

    def __init__(self, *args, account: Account, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['kind'].choices = EventKind.choices
        self.fields['race'].queryset = Event.objects.filter(
            Q(date__gte=timezone.localdate(), cancelled=False) | Q(pk=self.instance.race_id)
        ).filter(discipline__oris_id__in=settings.ORIS_RELAY_RACE_IDS).order_by('date')
        self.fields['leader'].queryset = Account.objects.order_by('-leader_priority', 'last_name', 'first_name')
        self.fields['leader'].initial = account.pk
        self.fields['legs'].required = False
        self.fields['legs'].min_value, self.fields['legs'].max_value = 2, 10

        if self.instance.pk:
            # The questions and the entries depend on the kind
            del self.fields['kind']
        self.questions = self._add_question_fields()

    @property
    def event_kind(self) -> str:
        if self.instance.pk:
            return self.instance.kind
        kind = self.data.get(self.add_prefix('kind')) if self.is_bound else self.initial.get('kind')
        return kind if kind in EventKind.values else EventKind.TRAINING.value

    @property
    def kind_choices(self):
        return self['kind'] if 'kind' in self.fields else None

    def _add_question_fields(self) -> typing.List[dict]:
        saved = {question.kind: question.options for question in self.instance.questions.all()} \
            if self.instance.pk else {}
        rows = []
        for kind, label in QuestionKind.choices:
            asked = kind in saved if self.instance.pk else kind in DEFAULT_QUESTIONS[self.event_kind]
            options = saved.get(kind) or get_default_options(self.event_kind, kind)
            self.fields[f'ask_{kind}'] = forms.BooleanField(label=label, required=False, initial=asked)
            self.fields[f'options_{kind}'] = forms.CharField(
                label=_('Možnosti oddělené čárkou'), required=False, initial=', '.join(options),
                widget=forms.Textarea(attrs={'rows': 2}),
            )
            rows.append({'kind': kind, 'ask': self[f'ask_{kind}'], 'options': self[f'options_{kind}']})
        return rows

    @property
    def defaults(self) -> dict:
        """For the script that changes the questions with the kind of the event."""
        return {
            event_kind: {
                kind: {
                    'asked': kind in DEFAULT_QUESTIONS[event_kind],
                    'options': ', '.join(get_default_options(event_kind, kind)),
                } for kind in QuestionKind.values
            } for event_kind in EventKind.values
        }

    def clean(self):
        cleaned_data = super().clean()
        kind = self.instance.kind if self.instance.pk else cleaned_data.get('kind')
        if kind == EventKind.RELAY:
            if not cleaned_data.get('race') and 'race' not in self.errors:
                self.add_error('race', _('Vyber závod.'))
            cleaned_data.update(own_name='', own_place='', date_from=None, date_to=None, time_from=None)
            for name in ('own_name', 'own_place', 'date_from', 'date_to', 'time_from'):
                self.errors.pop(name, None)
        else:
            cleaned_data['race'] = None
            self.errors.pop('race', None)
            for name in self.OWN_FIELDS:
                if not cleaned_data.get(name) and name not in self.errors:
                    self.add_error(name, _('Toto pole je třeba vyplnit.'))
        if not cleaned_data.get('legs'):
            cleaned_data['legs'] = 3

        self._clean_dates(cleaned_data)
        self._clean_questions(cleaned_data)
        return cleaned_data

    def _clean_dates(self, cleaned_data):
        race = cleaned_data.get('race')
        first_day = race.date if race else cleaned_data.get('date_from')
        last_day = cleaned_data.get('date_to') or first_day
        deadline = cleaned_data.get('deadline')
        if first_day and last_day < first_day:
            self.add_error('date_to', _('Konec je dřív než začátek.'))
        elif last_day and deadline and timezone.localtime(deadline).date() > last_day:
            self.add_error('deadline', _('Přihlášky končí až po akci.'))

    def _clean_questions(self, cleaned_data):
        used = {}
        if self.instance.pk:
            for signup in self.instance.signups.all():
                for kind in signup.answers:
                    used.setdefault(kind, set()).update(signup.get_answers(kind))

        self.cleaned_questions = {}
        for row in self.questions:
            kind = row['kind']
            if not cleaned_data.get(f'ask_{kind}'):
                continue
            field = f'options_{kind}'
            options = split_options(cleaned_data.get(field) or '')
            # Otherwise the answers of the people would disappear from the totals
            missing = sorted(used.get(kind, set()) - set(options))
            if not options:
                self.add_error(field, _('Napiš aspoň jednu možnost.'))
            elif missing:
                self.add_error(field, _('Tohle už si někdo vybral, nech to v seznamu: %s') % ', '.join(missing))
            elif len(options) > MAX_OPTIONS or max(map(len, options)) > MAX_OPTION_LENGTH:
                self.add_error(field, _('Možností může být nejvýš %(count)s a každá nejvýš %(length)s znaků dlouhá.') % {
                    'count': MAX_OPTIONS, 'length': MAX_OPTION_LENGTH})
            self.cleaned_questions[kind] = options

    @transaction.atomic
    def save(self, commit=True):
        club_event = super().save()
        club_event.questions.exclude(kind__in=self.cleaned_questions).delete()
        for kind, options in self.cleaned_questions.items():
            Question.objects.update_or_create(club_event=club_event, kind=kind, defaults={'options': options})
        RelayLeg.objects.filter(team__club_event=club_event, number__gt=club_event.legs).delete()
        return club_event


class SignupForm(forms.ModelForm):
    """Answers to the questions of the event. The leader may leave them empty when somebody only calls."""

    class Meta:
        model = Signup
        fields = ['note']

    def __init__(self, *args, by_leader: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        self.by_leader = by_leader
        self.questions = self.instance.club_event.ordered_questions
        answers = self.instance.answers

        for question in self.questions:
            choices = [(option, option) for option in question.options]
            if question.is_multiple:
                field = forms.MultipleChoiceField(
                    choices=choices, widget=forms.CheckboxSelectMultiple, required=False,
                    initial=self.instance.get_answers(question.kind))
            else:
                empty = _('zatím nevím') if by_leader else _('Vyber…')
                field = forms.ChoiceField(
                    choices=[('', empty), *choices], required=False, initial=answers.get(question.kind, ''))
            field.label = question.get_kind_display()
            self.fields[question.kind] = field
            if question.kind == QuestionKind.TRANSPORT and DRIVER in question.options:
                self.fields['seats'] = forms.IntegerField(
                    label=_('Kolik lidí vezmeš s sebou'), min_value=1, max_value=8, required=False,
                    initial=self.instance.seats,
                    widget=forms.NumberInput(attrs={'data-shown-for': DRIVER}))

        self.fields['note'].label = _('Poznámka') if by_leader else _('Poznámka, uvidí ji jen vedoucí')
        self.order_fields([name for name in self.fields if name != 'note'] + ['note'])

    @property
    def missing(self) -> typing.List[str]:
        return [
            question.get_kind_display() for question in self.questions
            if not question.is_multiple and not self.cleaned_data.get(question.kind)
        ]

    def clean(self):
        cleaned_data = super().clean()
        if not self.by_leader and not self.errors and self.missing:
            raise ValidationError(_('Ještě vyber: %s') % ', '.join(self.missing))
        if cleaned_data.get(QuestionKind.TRANSPORT.value) == DRIVER:
            if not self.by_leader and 'seats' not in self.errors and not cleaned_data.get('seats'):
                self.add_error('seats', _('Napiš, kolik lidí vezmeš.'))
        else:
            cleaned_data['seats'] = None
        return cleaned_data

    def save(self, commit=True):
        self.instance.answers = {
            question.kind: self.cleaned_data[question.kind] for question in self.questions
            if self.cleaned_data[question.kind]
        }
        self.instance.seats = self.cleaned_data.get('seats')
        return super().save(commit)


class GuestForm(SignupForm):
    """Somebody from another club without an account in the IS."""

    class Meta:
        model = Signup
        fields = ['guest_name', 'guest_club', 'guest_birthday', 'guest_gender', 'guest_phone', 'guest_address', 'note']
        widgets = {
            'guest_birthday': date_input(),
            'guest_phone': forms.TextInput(attrs={'type': 'tel'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, by_leader=True, **kwargs)
        # The checks of the relays need the age and the gender
        for name in ('guest_name', 'guest_birthday', 'guest_gender'):
            self.fields[name].required = True

    def clean_guest_birthday(self):
        birthday = self.cleaned_data['guest_birthday']
        if birthday > timezone.localdate() or birthday.year < 1900:
            raise ValidationError(_('Zkontroluj datum narození.'))
        return birthday
