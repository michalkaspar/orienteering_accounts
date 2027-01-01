from django.urls import path, re_path, include

from orienteering_accounts.account.views import ComplaintCreateView, ComplaintListView, ComplaintAnswerView
from orienteering_accounts.account.views import (
    AccountListView, AccountExportView, AccountDetailView, AccountEditView, TransactionCreate, RoleListView,
    RoleAddView, RoleEditView, AccountTransactionsEmbeddedView, AccountTransactionsView, PaymentPeriodEditView,
    PaymentPeriodListView,
    PaymentPeriodCreateView, TransactionEdit, TransactionDelete, ClubroomChipNumberView, ClubroomChipNumberExportView,
    BankTransactionListView, AllBankTransactionsView, AccountPasswordSetView, AccountPasswordLinkSendView,
    MembershipSeasonListView,
    MembershipSeasonCreateView, MembershipSeasonEditView, MembershipSeasonPreviewView, BankTransactionAssignView,
    MembershipCheckView, RaceSupportView, PersonalDataView
)

app_name = 'accounts'

role_urlpatterns = ([
    path('', RoleListView.as_view(), name='list'),
    path('add/', RoleAddView.as_view(), name='add'),
    path('<int:pk>/edit/', RoleEditView.as_view(), name='edit'),
], 'role')


payment_period_urlpatterns = ([
    path('', PaymentPeriodListView.as_view(), name='list'),
    path('add/', PaymentPeriodCreateView.as_view(), name='add'),
    path('<int:pk>/edit/', PaymentPeriodEditView.as_view(), name='edit'),
], 'payment_period')


season_urlpatterns = ([
    path('', MembershipSeasonListView.as_view(), name='list'),
    path('add/', MembershipSeasonCreateView.as_view(), name='add'),
    path('<int:pk>/edit/', MembershipSeasonEditView.as_view(), name='edit'),
    re_path(r'^(?P<pk>\d+)/preview/(?P<member>small|youth|adult|inactive)/$', MembershipSeasonPreviewView.as_view(), name='preview'),
], 'season')


urlpatterns = [
    path('', AccountListView.as_view(), name='list'),
    path('export/', AccountExportView.as_view(), name='export'),
    path('membership-check/', MembershipCheckView.as_view(), name='membership_check'),
    path('race-support/', RaceSupportView.as_view(), name='race_support'),
    path('clubroom-chip-list/', ClubroomChipNumberView.as_view(), name='clubroom_chip_list'),
    path('clubroom-chip-list/export/', ClubroomChipNumberExportView.as_view(), name='clubroom_chip_list_export'),
    path('role/', include(role_urlpatterns)),
    path('payment_period/', include(payment_period_urlpatterns)),
    path('season/', include(season_urlpatterns)),
    path('<int:pk>/', AccountDetailView.as_view(), name='detail'),
    path('<int:pk>/edit/', AccountEditView.as_view(), name='edit'),
    path('<int:pk>/personal-data/', PersonalDataView.as_view(), name='personal_data'),
    path('<int:pk>/password-change/', AccountPasswordSetView.as_view(), name='password_change'),
    path('<int:pk>/password-link/', AccountPasswordLinkSendView.as_view(), name='password_link_send'),
    path('<int:pk>/transaction/add/', TransactionCreate.as_view(), name='transaction_add'),
    path('transaction/<int:pk>/edit/', TransactionEdit.as_view(), name='transaction_edit'),
    path('transaction/<int:pk>/delete/', TransactionDelete.as_view(), name='transaction_delete'),
    path('transactions/', AccountTransactionsEmbeddedView.as_view(), name='embedded'),
    path('transactions/<uuid:key>/', AccountTransactionsView.as_view(), name='transactions'),
    path('transactions/<uuid:key>/<int:pk>/complaint/', ComplaintCreateView.as_view(), name='complaint_add'),
    path('complaints/', ComplaintListView.as_view(), name='complaints'),
    path('complaints/<int:pk>/', ComplaintAnswerView.as_view(), name='complaint_answer'),
    path('bank-transactions/', BankTransactionListView.as_view(), name='bank_transactions'),
    path('all-bank-transactions/', AllBankTransactionsView.as_view(), name='all_bank_transactions'),
    path('all-bank-transactions/<int:pk>/assign/', BankTransactionAssignView.as_view(), name='bank_transaction_assign'),
]
