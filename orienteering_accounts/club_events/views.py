from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import CreateView, ListView, TemplateView, UpdateView

from orienteering_accounts.account import perms
from orienteering_accounts.account.models import Account
from orienteering_accounts.club_events.contacts import create_lodging_sheet, create_vcards, get_contacts
from orienteering_accounts.club_events.forms import ClubEventForm, GuestForm, SignupForm
from orienteering_accounts.club_events.models import ClubEvent, RelayLeg, Signup, get_managed_accounts
from orienteering_accounts.core.mixins import PermissionsRequiredMixin, has_any_permission

PAST_EVENTS_DAYS = 90


class ClubEventList(LoginRequiredMixin, ListView):
    template_name = 'club_events/list.html'

    def get_queryset(self):
        return ClubEvent.objects.with_dates().prefetch_related('signups')

    def get_context_data(self, **kwargs):
        context_data = super().get_context_data(**kwargs)
        account = self.request.user
        family = {member.pk: member for member in get_managed_accounts(account)}
        manages_all = has_any_permission(account, perms.club_event_manage_all_perms)

        today = timezone.localdate()
        events = self.object_list.filter(last_day__gte=today - timedelta(days=PAST_EVENTS_DAYS)).order_by('first_day')
        upcoming, past = [], []
        for event in events:
            event.signed_up = [
                family[signup.account_id].first_name for signup in event.signups.all() if signup.account_id in family
            ]
            event.managed = manages_all or event.leader_id == account.pk
            (upcoming if event.last_day >= today else past).append(event)

        context_data.update(
            upcoming=upcoming, past=past[::-1], can_create=has_any_permission(account, perms.club_event_create_perms))
        return context_data


class ClubEventMixin(LoginRequiredMixin):

    @cached_property
    def club_event(self) -> ClubEvent:
        return get_object_or_404(ClubEvent.objects.select_related('race', 'leader'), pk=self.kwargs['pk'])


# ---------- Member ----------

class ClubEventDetail(ClubEventMixin, View):

    def get(self, request, pk):
        return self.render_page()

    def render_page(self, form: SignupForm = None):
        event = self.club_event
        signups = {signup.account_id: signup for signup in event.people if signup.account_id}
        people = [
            {'account': account, 'signup': signups.get(account.pk)} for account in get_managed_accounts(self.request.user)
        ]
        opened = form.instance.account_id if form else self._get_opened_account()
        for person in people:
            if person['account'].pk == opened and not event.is_closed:
                person['form'] = form or SignupForm(
                    instance=person['signup'] or Signup(club_event=event, account=person['account']))

        return render(self.request, 'club_events/detail.html', {
            'club_event': event,
            'people': people,
            'managed': event.is_managed_by(self.request.user),
        })

    def _get_opened_account(self):
        value = self.request.GET.get('form', '')
        return int(value) if value.isdecimal() else None


def lock(event: ClubEvent):
    """Until the end of the request, so that a double click does not create two entries."""
    ClubEvent.objects.select_for_update().get(pk=event.pk)


class MemberActionMixin:
    """Changes of an own entry or of an entry of an own child, until the deadline."""

    def get_account(self) -> Account:
        account = next(
            (account for account in get_managed_accounts(self.request.user) if account.pk == self.kwargs['account_pk']),
            None)
        if account is None:
            raise PermissionDenied()
        return account

    def redirect(self):
        return HttpResponseRedirect(reverse('club_events:detail', args=[self.club_event.pk]))

    def refuse_closed(self):
        messages.error(self.request, _('Přihlášky už skončily. Změnu domluv s vedoucím akce.'))
        return self.redirect()


class MemberSignup(MemberActionMixin, ClubEventDetail):
    http_method_names = ['post']

    def post(self, request, pk, account_pk):
        account = self.get_account()
        if self.club_event.is_closed:
            return self.refuse_closed()

        lock(self.club_event)
        signup = self.club_event.signups.filter(account=account).first() \
            or Signup(created_by=request.user, account=account)
        signup.club_event = self.club_event
        form = SignupForm(request.POST, instance=signup)
        if not form.is_valid():
            return self.render_page(form)
        form.save().sync_charge(request.user.full_name)
        messages.success(request, _('%s: přihláška je uložená.') % account.full_name)
        return self.redirect()


class MemberWithdraw(MemberActionMixin, ClubEventMixin, View):

    def post(self, request, pk, account_pk):
        account = self.get_account()
        if self.club_event.is_closed:
            return self.refuse_closed()
        lock(self.club_event)
        for signup in self.club_event.signups.filter(account=account):
            signup.withdraw()
        messages.success(request, _('%s: přihláška je zrušená.') % account.full_name)
        return self.redirect()


# ---------- Leader ----------

class LeaderMixin(ClubEventMixin):
    """Only the leader of the event and those who manage all the events."""

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not self.club_event.is_managed_by(request.user):
            raise PermissionDenied()
        return super().dispatch(request, *args, **kwargs)

    def redirect(self, anchor: str = ''):
        return HttpResponseRedirect(reverse('club_events:manage', args=[self.club_event.pk]) + anchor)


class ClubEventFormMixin:
    model = ClubEvent
    form_class = ClubEventForm
    template_name = 'club_events/edit.html'

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), 'account': self.request.user}

    def form_valid(self, form):
        if form.instance.pk:
            lock(form.instance)
        response = super().form_valid(form)
        self.object.sync_charges(self.request.user.full_name)
        messages.success(self.request, _('Uloženo'))
        return response


class ClubEventCreate(LoginRequiredMixin, PermissionsRequiredMixin, ClubEventFormMixin, CreateView):
    permissions_required = perms.club_event_create_perms

    def get_initial(self):
        return {'kind': 'training'}

    def get_success_url(self):
        if self.object.is_managed_by(self.request.user):
            return reverse('club_events:manage', args=[self.object.pk])
        return self.object.get_absolute_url()


class ClubEventEdit(LeaderMixin, ClubEventFormMixin, UpdateView):

    def get_success_url(self):
        if self.object.is_managed_by(self.request.user):
            return reverse('club_events:manage', args=[self.object.pk])
        return self.object.get_absolute_url()


class ClubEventDelete(LeaderMixin, View):

    def post(self, request, pk):
        if self.club_event.signups.exists():
            messages.error(request, _('Na akci už je někdo přihlášený, nejde smazat.'))
            return self.redirect()
        self.club_event.delete()
        messages.success(request, _('Akce je smazaná.'))
        return HttpResponseRedirect(reverse('club_events:list'))


class ClubEventCharge(LeaderMixin, View):
    """Takes the money from the accounts of the members."""

    def post(self, request, pk):
        lock(self.club_event)
        self.club_event.refresh_from_db()
        if not self.club_event.waits_for_charging:
            messages.error(request, _('Strhnout jde jednou a až po termínu přihlášek.'))
            return self.redirect('#money')
        self.club_event.charged_at = timezone.now()
        self.club_event.save(update_fields=['charged_at', 'modified'])
        self.club_event.sync_charges(request.user.full_name)
        messages.success(request, _('Částky jsou stržené z kont členů.'))
        return self.redirect('#money')


class ClubEventManage(LeaderMixin, TemplateView):
    template_name = 'club_events/manage.html'

    def get_context_data(self, **kwargs):
        context_data = super().get_context_data(**kwargs)
        event = self.club_event
        signed_up = [signup.account_id for signup in event.people if signup.account_id]
        context_data.update(
            club_event=event,
            totals=event.get_totals(),
            money=self._get_money(),
            others=Account.objects.exclude(pk__in=signed_up).order_by('last_name', 'first_name'),
        )
        if event.is_relay:
            context_data.update(self._get_relay_context())
        return context_data

    def _get_money(self) -> dict:
        people = self.club_event.people
        return {
            'members': sum(signup.price for signup in people if not signup.is_guest),
            'guests': [signup for signup in people if signup.is_guest and signup.price],
        }

    def _get_relay_context(self) -> dict:
        event = self.club_event
        teams = []
        assigned = set()
        for team in event.teams.all():
            team.club_event = event
            assigned.update(leg.signup_id for leg in team.ordered_legs)
            teams.append(team)
        unassigned = [signup for signup in event.people if signup.pk not in assigned]

        for team in teams:
            runners = {leg.number: leg.signup for leg in team.ordered_legs}
            team.slots = [
                {
                    'number': number,
                    'runner': runners.get(number),
                    'choices': sorted(
                        unassigned + ([runners[number]] if number in runners else []), key=lambda signup: signup.sorting_key),
                } for number in range(1, event.legs + 1)
            ]
            team.categories = list(dict.fromkeys([*event.relay_categories, team.category]))
        return {'teams': teams, 'unassigned': unassigned}


class RelayTeams(LeaderMixin, View):
    """Saves all the teams at once and then does what the pressed button says."""

    @transaction.atomic
    def post(self, request, pk):
        # Two leaders must not put one person into two teams at the same time
        event = ClubEvent.objects.select_for_update(of=('self',)).get(pk=pk)
        if not event.is_relay:
            raise Http404()

        changed = self._save_teams(event)
        action, _separator, value = request.POST.get('action', '').partition(':')
        if action == 'add':
            event.teams.create(category=event.relay_categories[0])
            changed = True
        elif action == 'remove' and value.isdecimal():
            changed = bool(event.teams.filter(pk=value).delete()[0]) or changed

        if action in ('publish', 'hide'):
            event.teams_published = action == 'publish'
            event.save(update_fields=['teams_published', 'modified'])
        elif changed and event.teams_published:
            event.teams_published = False
            event.save(update_fields=['teams_published', 'modified'])
            messages.warning(request, _('Sestavy se změnily, členové je teď nevidí. Až budou hotové, znovu je zveřejni.'))
        return self.redirect('#relays')

    def _save_teams(self, event) -> bool:
        signups = {str(signup.pk): signup for signup in event.signups.all()}
        before = self._get_state(event)
        chosen = {}
        for team in event.teams.all():
            category = self.request.POST.get(f'category_{team.pk}')
            if category is None:
                # The team was added meanwhile in another window
                chosen.update({leg.signup_id: None for leg in team.legs.all()})
                continue
            if category in event.relay_categories and category != team.category:
                team.category = category
                team.save(update_fields=['category'])
            for number in range(1, event.legs + 1):
                signup = signups.get(self.request.POST.get(f'leg_{team.pk}_{number}', ''))
                if signup is None:
                    continue
                if signup.pk in chosen:
                    messages.error(self.request, _('%s už v jiné štafetě je.') % signup.name)
                    continue
                chosen[signup.pk] = RelayLeg(team=team, number=number, signup=signup)

        legs = [leg for leg in chosen.values() if leg]
        kept = [signup_pk for signup_pk, leg in chosen.items() if leg is None]
        RelayLeg.objects.filter(team__club_event=event).exclude(signup__in=kept).delete()
        RelayLeg.objects.bulk_create(legs)
        return self._get_state(event) != before

    @staticmethod
    def _get_state(event) -> tuple:
        return (
            set(event.teams.values_list('pk', 'category')),
            set(RelayLeg.objects.filter(team__club_event=event).values_list('team', 'number', 'signup')),
        )


class LeaderSignupMixin(LeaderMixin):
    """The leader is not limited by the deadline and may leave the questions without an answer."""

    def get_signup(self) -> Signup:
        raise NotImplementedError()

    def get_form(self, data=None):
        signup = self.get_signup()
        signup.club_event = self.club_event
        if signup.is_guest:
            return GuestForm(data, instance=signup)
        return SignupForm(data, instance=signup, by_leader=True)

    def render_form(self, form):
        return render(self.request, 'club_events/leader_signup.html', {'club_event': self.club_event, 'form': form})

    def get(self, request, *args, **kwargs):
        return self.render_form(self.get_form())

    def post(self, request, *args, **kwargs):
        lock(self.club_event)
        form = self.get_form(request.POST)
        if not form.is_valid():
            return self.render_form(form)
        signup = form.save()
        signup.sync_charge(request.user.full_name)
        messages.success(request, _('%s: přihláška je uložená.') % signup.name)
        return self.redirect('#people')


class LeaderAddMember(LeaderSignupMixin, View):

    def get_signup(self):
        value = self.request.GET.get('account', '')
        account = get_object_or_404(Account, pk=value if value.isdecimal() else 0)
        signup = self.club_event.signups.filter(account=account).first()
        return signup or Signup(account=account, created_by=self.request.user)


class LeaderAddGuest(LeaderSignupMixin, View):

    def get_signup(self):
        return Signup(created_by=self.request.user)


class LeaderEditSignup(LeaderSignupMixin, View):

    def get_signup(self):
        return get_object_or_404(self.club_event.signups, pk=self.kwargs['signup_pk'])


class LeaderDeleteSignup(LeaderMixin, View):

    def post(self, request, pk, signup_pk):
        signup = get_object_or_404(self.club_event.signups, pk=signup_pk)
        signup.withdraw()
        messages.success(request, _('%s: přihláška je zrušená.') % signup.name)
        return self.redirect('#people')


class Contacts(LeaderMixin, View):

    def get(self, request, pk):
        contacts, available = get_contacts(self.club_event)
        response = render(request, 'club_events/contacts.html', {
            'club_event': self.club_event,
            'contacts': contacts,
            'available': available,
            'without_phone': [contact.signup.name for contact in contacts if not contact.phone],
        })
        response['Cache-Control'] = 'no-store'
        return response


class ContactsDownload(LeaderMixin, View):

    def get(self, request, pk):
        contacts, available = get_contacts(self.club_event)
        if not available and any(not contact.signup.is_guest for contact in contacts):
            # A file with only a part of the people would look complete
            messages.error(request, _('ORIS teď neodpovídá, zkus to za chvíli.'))
            return HttpResponseRedirect(reverse('club_events:contacts', args=[pk]))
        response = HttpResponse(self.create_file(contacts), content_type=self.content_type)
        response['Content-Disposition'] = f'attachment; filename="{self.filename}"'
        response['Cache-Control'] = 'no-store'
        return response


class ContactsFile(ContactsDownload):
    content_type = 'text/vcard; charset=utf-8'
    filename = 'kontakty.vcf'

    def create_file(self, contacts):
        return create_vcards(contacts)


class LodgingFile(ContactsDownload):
    content_type = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    filename = 'ubytovani.xlsx'

    def create_file(self, contacts):
        return create_lodging_sheet(self.club_event, contacts)
