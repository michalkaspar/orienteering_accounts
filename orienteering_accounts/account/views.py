import io
import logging
import time
from datetime import date
from decimal import Decimal

import xlsxwriter
import jwt

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.messages.views import SuccessMessageMixin
from django.contrib.auth.forms import PasswordChangeForm, SetPasswordForm
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.db.models import Sum
from django.http import HttpResponseRedirect, HttpResponse, Http404
from django.shortcuts import get_object_or_404, redirect, resolve_url
from django.urls import reverse, reverse_lazy
from django.utils.crypto import constant_time_compare
from django.utils.decorators import method_decorator
from django.views.generic.edit import FormView
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.debug import sensitive_post_parameters
from django.views.generic import CreateView, DetailView, UpdateView, ListView, TemplateView, DeleteView
from django.utils.translation import ugettext_lazy as _, gettext
from django_filters.views import FilterView

from orienteering_accounts.account.filters import AccountFilter
from orienteering_accounts.account.forms import TransactionAddForm, AccountEditForm, PaymentPeriodForm, \
    TransactionEditForm, MembershipSeasonForm, BankTransactionAssignForm
from orienteering_accounts.account.models import Transaction, Account, PaymentPeriod, BankTransaction, MembershipSeason
from orienteering_accounts.account import perms
from orienteering_accounts.account.forms import RoleForm
from orienteering_accounts.account.oidc import revoke_oauth_tokens
from orienteering_accounts.account.membership_check import get_membership_check
from orienteering_accounts.account.models import Role, password_link_valid_for


from django.contrib.auth.views import LoginView, PasswordChangeView, PasswordResetView, PasswordResetDoneView, \
    PasswordResetConfirmView

from orienteering_accounts.account import login_code
from orienteering_accounts.account.forms import LoginForm, LoginCodeForm, PasswordLinkRequestForm
from orienteering_accounts.account.tokens import build_password_link, password_link_token_generator
from orienteering_accounts.core.mixins import PermissionsRequiredMixin, has_any_permission
from orienteering_accounts.core.models import ChangeLog
from orienteering_accounts.entry.models import EntryCost

logger = logging.getLogger(__name__)


class PaymentPeriodListView(LoginRequiredMixin, PermissionsRequiredMixin, ListView):
    template_name = 'account/payment_period/list.html'
    model = PaymentPeriod
    permissions_required = perms.payment_period_view_perms


class PaymentPeriodCreateView(LoginRequiredMixin, PermissionsRequiredMixin, CreateView):
    model = PaymentPeriod
    form_class = PaymentPeriodForm
    template_name = 'account/payment_period/create.html'
    permissions_required = perms.payment_period_create_perms

    def get_success_url(self):
        return reverse('accounts:payment_period:list')


class PaymentPeriodEditView(LoginRequiredMixin, PermissionsRequiredMixin, UpdateView):
    model = PaymentPeriod
    form_class = PaymentPeriodForm
    template_name = 'account/payment_period/edit.html'
    permissions_required = perms.payment_period_edit_perms

    def get_success_url(self):
        return reverse('accounts:payment_period:list')


class MembershipSeasonListView(LoginRequiredMixin, PermissionsRequiredMixin, ListView):
    template_name = 'account/season/list.html'
    model = MembershipSeason
    permissions_required = perms.payment_period_view_perms


class MembershipSeasonEditMixin(LoginRequiredMixin, PermissionsRequiredMixin):
    model = MembershipSeason
    form_class = MembershipSeasonForm
    template_name = 'account/season/edit.html'
    permissions_required = perms.payment_period_edit_perms

    def get_success_url(self):
        return reverse('accounts:season:list')


class MembershipSeasonCreateView(MembershipSeasonEditMixin, CreateView):
    pass


class MembershipSeasonEditView(MembershipSeasonEditMixin, UpdateView):
    pass


class MembershipSeasonPreviewView(LoginRequiredMixin, PermissionsRequiredMixin, View):
    """The payment e-mail as a made-up member would get it. Sends nothing."""
    permissions_required = perms.payment_period_view_perms

    def get(self, request, pk, member):
        season = get_object_or_404(MembershipSeason, pk=pk)
        age = {'small': season.full_fee_from_age - 1, 'youth': season.youth_max_age}.get(member, season.youth_max_age + 1)
        account = Account(
            first_name='Jana', last_name='Ukázková', registration_number='TZL0000',
            born_year=(season.year - age) % 100, is_inactive_member=member == 'inactive',
        )
        return HttpResponse(account.render_payment_info_email(season))


LOGIN_CODE_PENDING = 'login_code_pending'


def default_login_url(account) -> str:
    if not has_any_permission(account, perms.account_view_perms):
        return reverse('accounts:transactions', args=[account.key])
    return resolve_url(settings.LOGIN_REDIRECT_URL)


def send_new_login_code(account):
    """Issue and e-mail a login code. Returns None on success, otherwise the message to show.
    Never raises: a cache or send failure must end the login, not log anyone in."""
    try:
        code = login_code.issue_code(account.pk)
    except login_code.TooManyCodes:
        return _('Příliš mnoho kódů za poslední hodinu. Zkus to později.')
    except Exception:
        logger.exception('Issuing a login code for %s failed.', account.registration_number)
        _discard_login_code(account)
        return _('Kód se nepodařilo odeslat. Zkus to za chvíli znovu.')
    try:
        account.send_login_code_email(code)
    except Exception:
        logger.exception('Sending the login code e-mail to %s failed.', account.registration_number)
        _discard_login_code(account)
        return _('Kód se nepodařilo odeslat. Zkus to za chvíli znovu.')
    return None


def _discard_login_code(account):
    try:
        login_code.discard_code(account.pk)
    except Exception:
        logger.exception('Discarding the login code of %s failed.', account.registration_number)


def requires_login_code(account) -> bool:
    return account.role is not None and account.role.requires_email_2fa


class AccountLoginView(LoginView):
    form_class = LoginForm
    redirect_authenticated_user = True

    def get_success_url(self) -> str:
        if self.get_redirect_url():
            return super().get_success_url()
        return default_login_url(self.request.user)

    def form_valid(self, form):
        # A new password check replaces any login that waited for a code.
        self.request.session.pop(LOGIN_CODE_PENDING, None)
        account = form.get_user()
        if not requires_login_code(account):
            return super().form_valid(form)
        # From here on login() must not be called: the account is authenticated only after the code.
        if not account.email:
            form.add_error(None, _('K tvé roli je povinný kód z e-mailu, ale v ISu nemáš uložený e-mail. '
                                   'Ozvi se správci klubu.'))
            return self.form_invalid(form)
        error = send_new_login_code(account)
        if error:
            form.add_error(None, error)
            return self.form_invalid(form)
        self.request.session[LOGIN_CODE_PENDING] = {
            'account_pk': account.pk,
            'backend': account.backend,
            'next': self.get_redirect_url(),
            'auth_hash': account.get_session_auth_hash(),
            'created': time.time(),
        }
        return redirect('login_code')


class LoginCodeView(FormView):
    template_name = 'registration/login_code.html'
    form_class = LoginCodeForm

    @method_decorator(sensitive_post_parameters('code'))
    @method_decorator(never_cache)
    def dispatch(self, request, *args, **kwargs):
        pending = request.session.get(LOGIN_CODE_PENDING)
        account = None
        if pending:
            account = Account.objects.select_related('role').filter(pk=pending['account_pk']).first()
        if account is None or not account.email or not requires_login_code(account) \
                or not self.pending_is_current(pending, account):
            request.session.pop(LOGIN_CODE_PENDING, None)
            if account is not None:
                _discard_login_code(account)
            messages.error(request, _('Kód už neplatí. Přihlas se znovu.'))
            return redirect('login')
        self.pending = pending
        self.account = account
        return super().dispatch(request, *args, **kwargs)

    @staticmethod
    def pending_is_current(pending, account) -> bool:
        """The pending login must be young and tied to the password it was started with."""
        auth_hash = pending.get('auth_hash')
        created = pending.get('created')
        if not auth_hash or not created:
            return False
        if not constant_time_compare(auth_hash, account.get_session_auth_hash()):
            return False
        return time.time() - created <= settings.LOGIN_CODE_PENDING_MAX_SECONDS

    def post(self, request, *args, **kwargs):
        if 'resend' in request.POST:
            error = send_new_login_code(self.account)
            if error:
                messages.error(request, error)
            else:
                messages.success(request, _('Poslali jsme ti nový kód.'))
            return redirect('login_code')
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        try:
            result = login_code.check_code(self.account.pk, form.cleaned_data['code'])
            if result == login_code.CodeResult.WRONG:
                left = login_code.attempts_left(self.account.pk)
        except Exception:
            logger.exception('Checking the login code of %s failed.', self.account.registration_number)
            form.add_error(None, _('Ověření se teď nepovedlo. Zkus to za chvíli znovu.'))
            return self.form_invalid(form)
        if result == login_code.CodeResult.OK:
            self.request.session.pop(LOGIN_CODE_PENDING, None)
            login(self.request, self.account, backend=self.pending['backend'])
            return HttpResponseRedirect(self.pending['next'] or default_login_url(self.account))
        if result == login_code.CodeResult.WRONG:
            form.add_error('code', gettext('Kód nesedí. Zbývá pokusů: %(left)s.') % {'left': left})
            return self.form_invalid(form)
        self.request.session.pop(LOGIN_CODE_PENDING, None)
        messages.error(self.request, _('Kód už neplatí. Přihlas se znovu.'))
        return redirect('login')

    def get_context_data(self, **kwargs):
        context_data = super().get_context_data(**kwargs)
        context_data.update(
            masked_email=login_code.mask_email(self.account.email),
            valid_minutes=settings.LOGIN_CODE_VALID_SECONDS // 60,
        )
        return context_data


class PasswordLinkRequestView(PasswordResetView):
    form_class = PasswordLinkRequestForm
    token_generator = password_link_token_generator
    template_name = 'registration/password_link_request.html'
    success_url = reverse_lazy('password_reset_done')


class PasswordLinkSentView(PasswordResetDoneView):
    template_name = 'registration/password_link_sent.html'

    def get_context_data(self, **kwargs):
        context_data = super().get_context_data(**kwargs)
        context_data.update(valid_for=password_link_valid_for())
        return context_data


class PasswordLinkConfirmView(SuccessMessageMixin, PasswordResetConfirmView):
    template_name = 'registration/password_link_confirm.html'
    success_url = reverse_lazy('login')
    success_message = _('Heslo je nastavené. Teď se můžeš přihlásit.')
    token_generator = password_link_token_generator

    def form_valid(self, form):
        response = super().form_valid(form)
        revoke_oauth_tokens(form.user)
        _discard_login_code(form.user)
        return response


class AccountListView(LoginRequiredMixin, PermissionsRequiredMixin, FilterView):
    template_name = 'account/list.html'
    filterset_class = AccountFilter
    permissions_required = perms.account_view_perms

    def get_context_data(self, *, object_list=None, **kwargs):
        context_data = super().get_context_data(object_list=object_list, **kwargs)
        if 'o' in self.request.GET:
            ordering = self.request.GET['o']
            if ordering.startswith('-'):
                context_data.update(descendant=False)
            else:
                context_data.update(descendant=True)
            context_data.update(ordering=ordering)
        return context_data


class AccountExportView(LoginRequiredMixin, PermissionsRequiredMixin, View):
    permissions_required = perms.account_view_perms

    def get(self, *args, **kwargs):
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output)
        worksheet = workbook.add_worksheet()

        worksheet.set_column(0, 0, width=20)
        worksheet.set_column(0, 1, width=20)
        worksheet.set_column(0, 2, width=20)
        worksheet.set_column(0, 3, width=20)

        worksheet.write(0, 0, gettext('Jméno a Příjmení'))
        worksheet.write(0, 1, gettext('Registrační číslo'))
        worksheet.write(0, 2, gettext('Příspěvky uhrazeny'))
        worksheet.write(0, 3, gettext('Dluhy uhrazeny'))

        for i, account in enumerate(Account.objects.order_by('last_name')):

            row = i+1

            worksheet.write(row, 0, account.full_name_inv)
            worksheet.write(row, 1, account.registration_number)
            worksheet.write(row, 2, gettext('ANO') if account.club_membership_paid else gettext('NE'))
            worksheet.write(row, 3, gettext('ANO') if account.debts_paid else gettext('NE'))

        worksheet.fit_to_pages(1, 0)
        workbook.close()
        output.seek(0)

        response = HttpResponse(
            ContentFile(output.read()),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        response['Content-Disposition'] = 'attachment; filename=accounts.xlsx'

        return response


class AccountDetailView(LoginRequiredMixin, PermissionsRequiredMixin, DetailView):
    queryset = Account.all_objects.all()
    template_name = 'account/detail.html'
    permissions_required = perms.account_view_perms


class AccountEditView(LoginRequiredMixin, PermissionsRequiredMixin, UpdateView):
    queryset = Account.all_objects.all()
    template_name = 'account/edit.html'
    permissions_required = perms.account_edit_perms
    form_class = AccountEditForm

    def get_success_url(self):
        return reverse('accounts:detail', args=[self.object.pk])

    def form_valid(self, form: AccountEditForm):
        response = super().form_valid(form)
        emails = [self.object.email, self.object.email2]
        emails_before = [form.email_before, form.email2_before]
        if emails != emails_before:
            self.object.remove_from_google_workspace_group(
                emails=[email for email in emails_before if email not in emails]
            )
            if self.object.is_active and not self.object.removed_from_google_workspace:
                self.object.add_to_google_workspace_group()
        if 'is_active' in form.changed_data and not self.object.is_active:
            self.object.remove_from_google_workspace_group()
        return response


class AccountPasswordSetView(LoginRequiredMixin, PermissionsRequiredMixin, PasswordChangeView):
    template_name = 'account/password_change.html'
    permissions_required = perms.account_edit_perms
    form_class = SetPasswordForm

    def get_success_url(self):
        return reverse('accounts:detail', args=[self.kwargs['pk']])

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs.update(user=get_object_or_404(Account, pk=self.kwargs['pk']))
        return kwargs

    def form_valid(self, form):
        response = super().form_valid(form)
        revoke_oauth_tokens(form.user)
        _discard_login_code(form.user)
        return response

    def get_context_data(self, **kwargs):
        context_data = super().get_context_data(**kwargs)
        context_data.update(object=context_data['form'].user, valid_for=password_link_valid_for())
        return context_data


class AccountPasswordLinkSendView(LoginRequiredMixin, PermissionsRequiredMixin, View):
    """An administrator sends a member the link to set a password. The limits of the public form do not apply."""
    permissions_required = perms.account_edit_perms
    http_method_names = ['post']

    def post(self, request, pk):
        account = get_object_or_404(Account, pk=pk)
        password_page = HttpResponseRedirect(reverse('accounts:password_change', args=[account.pk]))
        if not account.email:
            messages.error(request, _('Odkaz nejde poslat, člen nemá v ISu e-mail.'))
            return password_page
        try:
            account.send_password_link_email(build_password_link(request, account), sent_by_admin=True)
        except Exception:
            logger.exception('Sending the password link e-mail to %s failed.', account.registration_number)
            messages.error(request, _('E-mail se nepodařilo odeslat. Zkuste to prosím znovu.'))
            return password_page
        messages.success(request, _('Odkaz pro nastavení hesla je odeslaný na: %(emails)s') % {
            'emails': ', '.join(account.email_recipients),
        })
        return HttpResponseRedirect(account.get_absolute_url())


class TransactionCreate(LoginRequiredMixin, PermissionsRequiredMixin, CreateView):
    template_name = 'transaction/create.html'
    model = Transaction
    form_class = TransactionAddForm
    permissions_required = perms.transaction_create_perms

    def get_form(self, *args, **kwargs):
        form = super(TransactionCreate, self).get_form(*args, **kwargs)
        form.fields['account'].widget = forms.HiddenInput()
        form.fields['account'].required = False
        return form

    def get_initial(self):
        initial = super().get_initial()
        initial.update(
            account=self.kwargs['pk']
        )
        return initial

    def get_account(self):
        return get_object_or_404(Account, id=self.kwargs['pk'])

    def get_context_data(self, **kwargs):
        context_data = super().get_context_data(**kwargs)
        context_data.update(account=self.get_account())
        return context_data

    def form_valid(self, form):
        # Entry rights in ORIS are handled by account/signals.py after the commit
        with transaction.atomic():
            created_transaction = form.save()
            Transaction.objects.filter(pk=created_transaction.pk).update(author_name=self.request.user.full_name)
            ChangeLog.objects.create(
                owner_id=self.request.user.pk,
                instance_type=ContentType.objects.get_for_model(Transaction),
                instance_id=created_transaction.pk,
                change_type=ChangeLog.ChangeType.CREATE
            )

        return HttpResponseRedirect(self.get_success_url())

    def get_success_url(self):
        return reverse('accounts:detail', args=[self.kwargs['pk']])


class TransactionEdit(LoginRequiredMixin, PermissionsRequiredMixin, UpdateView):
    template_name = 'transaction/edit.html'
    model = Transaction
    form_class = TransactionEditForm
    permissions_required = perms.transaction_edit_perms

    def get_success_url(self):
        return reverse('accounts:detail', args=[self.get_form().instance.account.pk])


class TransactionDelete(LoginRequiredMixin, PermissionsRequiredMixin, DeleteView):
    template_name = 'transaction/delete.html'
    model = Transaction
    form_class = TransactionEditForm
    permissions_required = perms.transaction_edit_perms

    def get_success_url(self):
        return reverse('accounts:detail', args=[self.object.account.pk])


@method_decorator(xframe_options_exempt, name='dispatch')
class AccountTransactionsEmbeddedView(TemplateView):
    template_name = 'account/embedded.html'

    def get(self, request, *args, **kwargs):
        token = request.GET.get('auth')

        if not token:
            return HttpResponse('Auth token is missing', status=400)

        try:
            payload = jwt.decode(token, settings.API_SECRET, algorithms='HS256')
        except jwt.InvalidTokenError:
            return HttpResponse('Token is invalid', status=401)

        if 'registration_number' not in payload:
            return HttpResponse('Token is invalid', status=401)

        registration_number = payload['registration_number']

        if not registration_number:
            raise Http404()
            
        registration_number = registration_number.replace('MTBO', '')

        self.account = get_object_or_404(Account, registration_number=registration_number)

        return super().get(request, *args, **kwargs)


    def get_context_data(self, **kwargs):
        context_data = super().get_context_data(**kwargs)
        context_data.update(
            account=self.account
        )
        return context_data


@method_decorator(xframe_options_exempt, name='dispatch')
class AccountTransactionsView(TemplateView):
    template_name = 'account/transactions.html'

    def get(self, request, *args, **kwargs):
        self.account = get_object_or_404(Account, key=kwargs['key'])
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context_data = super().get_context_data(**kwargs)
        context_data.update(
            account=self.account
        )
        return context_data


class RoleListView(LoginRequiredMixin, PermissionsRequiredMixin, ListView):
    model = Role
    permissions_required = perms.role_view_perms
    template_name = 'account/role/list.html'


class RoleAddView(LoginRequiredMixin, PermissionsRequiredMixin, CreateView):
    model = Role
    permissions_required = perms.role_add_perms
    template_name = 'account/role/edit.html'
    form_class = RoleForm

    def get_success_url(self):
        return reverse('accounts:role:list')


class RoleEditView(LoginRequiredMixin, PermissionsRequiredMixin, UpdateView):
    model = Role
    permissions_required = perms.role_edit_perms
    template_name = 'account/role/edit.html'
    form_class = RoleForm

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['accounts_without_email'] = self.object.accounts.filter(
            Q(email__isnull=True) | Q(email='')
        ).order_by('last_name', 'first_name')
        return context

    def get_success_url(self):
        return reverse('accounts:role:list')


class ClubroomChipNumberView(LoginRequiredMixin, PermissionsRequiredMixin, ListView):
    permissions_required = perms.account_edit_perms
    template_name = 'account/clubroom_chip_list.html'
    queryset = Account.all_objects.exclude(clubroom_chip_number='')

    def get_queryset(self):
        qs = super().get_queryset()
        ordering = self.request.GET.getlist('o')  # TODO add to Mixin
        return qs.order_by(*ordering)


class ClubroomChipNumberExportView(LoginRequiredMixin, PermissionsRequiredMixin, View):
    permissions_required = perms.account_view_perms

    def get(self, *args, **kwargs):
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output)
        worksheet = workbook.add_worksheet()

        worksheet.set_column(0, 0, width=20)
        worksheet.set_column(0, 1, width=20)
        worksheet.set_column(0, 2, width=20)

        worksheet.write(0, 0, gettext('Jméno a Příjmení'))
        worksheet.write(0, 1, gettext('Registrační číslo'))
        worksheet.write(0, 2, gettext('Číslo čipu'))

        for i, account in enumerate(Account.all_objects.exclude(clubroom_chip_number='').order_by('last_name')):

            row = i+1

            worksheet.write(row, 0, account.full_name_inv)
            worksheet.write(row, 1, account.registration_number)
            worksheet.write(row, 2, account.clubroom_chip_number)

        worksheet.fit_to_pages(1, 0)
        workbook.close()
        output.seek(0)

        response = HttpResponse(
            ContentFile(output.read()),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        response['Content-Disposition'] = 'attachment; filename=accounts.xlsx'

        return response


class BankTransactionListView(LoginRequiredMixin, PermissionsRequiredMixin, ListView):
    model = BankTransaction
    permissions_required = perms.bank_transaction_view_perms
    template_name = 'account/bank_transaction/list.html'
    ordering = ['-date']

    def get_queryset(self):
        # Only show transactions that are linked to an account
        return BankTransaction.objects.filter(account__isnull=False).order_by(*self.ordering)


class AllBankTransactionsView(LoginRequiredMixin, PermissionsRequiredMixin, ListView):
    model = BankTransaction
    permissions_required = perms.all_bank_transaction_view_perms
    template_name = 'account/all_bank_transactions/list.html'
    ordering = ['-date']

    def get_queryset(self):
        transactions = BankTransaction.objects.select_related('account').order_by(*self.ordering)
        if 'unassigned' in self.request.GET:
            transactions = transactions.filter(account__isnull=True, amount__gt=0)
        return transactions

    def get_context_data(self, **kwargs):
        context_data = super().get_context_data(**kwargs)
        context_data.update(
            only_unassigned='unassigned' in self.request.GET,
            can_assign=perms.assign_bank_transaction(self.request.user),
        )
        return context_data


class BankTransactionAssignView(LoginRequiredMixin, PermissionsRequiredMixin, FormView):
    template_name = 'account/all_bank_transactions/assign.html'
    form_class = BankTransactionAssignForm
    permissions_required = perms.bank_transaction_assign_perms

    @transaction.atomic
    def dispatch(self, request, *args, **kwargs):
        return super().dispatch(request, *args, **kwargs)

    def get_bank_transaction(self):
        # The lock and the filter keep two administrators from charging one payment twice
        return get_object_or_404(
            BankTransaction.objects.select_for_update(), pk=self.kwargs['pk'], account__isnull=True, amount__gt=0
        )

    def get_form_kwargs(self):
        self.bank_transaction = self.get_bank_transaction()
        return {**super().get_form_kwargs(), 'bank_transaction': self.bank_transaction}

    def get_context_data(self, **kwargs):
        context_data = super().get_context_data(**kwargs)
        context_data.update(bank_transaction=self.bank_transaction)
        return context_data

    def form_valid(self, form):
        account = form.cleaned_data['account']
        created_transaction = self.bank_transaction.assign_to_account(
            account, form.cleaned_data['purpose'], form.cleaned_data['period'], self.request.user.full_name
        )
        ChangeLog.objects.create(
            owner_id=self.request.user.pk,
            instance_type=ContentType.objects.get_for_model(Transaction),
            instance_id=created_transaction.pk,
            change_type=ChangeLog.ChangeType.CREATE
        )
        return HttpResponseRedirect(reverse('accounts:detail', args=[account.pk]))


class MembershipCheckView(LoginRequiredMixin, PermissionsRequiredMixin, TemplateView):
    template_name = 'account/membership_check.html'
    permissions_required = perms.account_view_perms

    def get_context_data(self, **kwargs):
        context_data = super().get_context_data(**kwargs)
        try:
            context_data['check'] = get_membership_check()
        except Exception:
            logger.exception('Membership check failed')
        return context_data


class RaceSupportView(LoginRequiredMixin, PermissionsRequiredMixin, TemplateView):
    """How much the club paid for the races of every member in one year."""
    template_name = 'account/race_support.html'
    permissions_required = perms.account_view_perms

    def get_context_data(self, **kwargs):
        costs = EntryCost.objects.filter(entry__event__bills_solved=True)
        years = [day.year for day in costs.dates('entry__event__date', 'year', order='DESC')] or [date.today().year]
        requested = self.request.GET.get('year', '')
        year = int(requested) if requested.isdigit() and int(requested) in years else years[0]

        # The club never pays for food
        kinds = [(kind, label) for kind, label in EntryCost.Kind.choices if kind != EntryCost.Kind.FOOD]
        members = {}
        for row in costs.filter(entry__event__date__year=year).values('entry__account', 'kind').annotate(
            club=Sum('club_amount'), price=Sum('price')
        ).order_by():
            member = members.setdefault(row['entry__account'], {'by_kind': dict.fromkeys(dict(kinds), Decimal(0)), 'paid': Decimal(0)})
            member['paid'] += row['price'] - row['club']
            if row['kind'] in member['by_kind']:
                member['by_kind'][row['kind']] += row['club']

        rows = [
            {
                'account': account,
                'amounts': list(members[account.pk]['by_kind'].values()),
                'club': sum(members[account.pk]['by_kind'].values()),
                'paid': members[account.pk]['paid'],
            }
            for account in Account.all_objects.filter(pk__in=members).order_by('last_name', 'first_name')
        ]
        return super().get_context_data(
            **kwargs, year=year, years=years, kinds=[label for _kind, label in kinds], rows=rows,
            totals=[sum(amounts) for amounts in zip(*(row['amounts'] for row in rows))],
            club=sum(row['club'] for row in rows), paid=sum(row['paid'] for row in rows),
        )
