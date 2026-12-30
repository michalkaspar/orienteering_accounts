from decimal import Decimal

import django_filters
from crispy_forms.helper import FormHelper
from crispy_forms.layout import Layout, ButtonHolder, HTML
from django.db.models import Sum, Q, F, Max
from django.db.models.functions import Coalesce
from django.urls import reverse

from orienteering_accounts.account.models import Account, Transaction
from django.utils.translation import ugettext_lazy as _

from orienteering_accounts.core.utils.forms import YES_NO_CHOICES


class AccountFilter(django_filters.FilterSet):
    is_active = django_filters.BooleanFilter(
        field_name='is_active',
        label=_('Aktivní')
    )

    class Meta:
        model = Account
        fields = ['is_active']

    def __init__(self, data=None, *args, **kwargs):
        super().__init__(data, queryset=Account.all_objects.all(), *args, **kwargs)

        if data:
            if 'is_active' not in data:
                data._mutable = True
                data['is_active'] = True
        else:
            self.form.initial['is_active'] = True

        self.form.fields['is_active'].widget.choices = YES_NO_CHOICES

        self.form.helper = FormHelper()
        self.form.helper.form_method = 'GET'
        self.form.helper.layout = Layout(
            'is_active',
            ButtonHolder(
                HTML(f'<a href="{reverse("accounts:export")}" class="btn btn-secondary">{_("Export")}</a>'),
                css_class="modal-footer"
            )
        )

    @property
    def qs(self):
        queryset = super().qs.distinct()

        if 'is_active' not in self.request.GET:
            queryset = queryset.filter(is_active=True)

        queryset = queryset.annotate(
            membership_paid_to=Max(
                'transactions__period__date_to', filter=Q(
                    transactions__purpose=Transaction.TransactionPurpose.CLUB_MEMBERSHIP
                )
            )
        )
        if 'o' in self.request.GET:
            ordering = self.request.GET['o']

            if 'balance' in ordering:
                queryset = queryset.annotate(
                    balance_=F('init_balance') + Coalesce(Sum(
                        'transactions__amount',
                        filter=~Q(transactions__purpose=Transaction.TransactionPurpose.CLUB_MEMBERSHIP)
                    ), Decimal(0))
                ).order_by(f'{"-" if "-" in ordering else ""}balance_')
            else:
                queryset = queryset.order_by(ordering)
        else:
            queryset = queryset.order_by('last_name')

        return queryset
