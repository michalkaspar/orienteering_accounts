from django.urls import path

from orienteering_accounts.event.payment_views import EventPaymentAdd, EventPaymentDetails, EventPaymentOrderCreate, \
    EventPaymentRemove, EventPayments
from orienteering_accounts.event.views import EventList, EventDetail, EventBills, EventBillsSuccess, EventEntries, EventEntriesPreview, \
    LeaderRules

app_name = 'events'

urlpatterns = [
    path('', EventList.as_view(), name='list'),
    path('payments/', EventPayments.as_view(), name='payments'),
    path('payments/<int:pk>/remove/', EventPaymentRemove.as_view(), name='payment_remove'),
    path('payments/details/<str:token>/', EventPaymentDetails.as_view(), name='payment_details'),
    path('<int:pk>/payments/order/', EventPaymentOrderCreate.as_view(), name='payment_order'),
    path('<int:pk>/payments/add/', EventPaymentAdd.as_view(), name='payment_add'),
    path('leader-rules/', LeaderRules.as_view(), name='leader_rules'),
    path('<int:pk>/', EventDetail.as_view(), name='detail'),
    path('<int:pk>/entries', EventEntries.as_view(), name='entries'),
    path('<int:pk>/entries/<uuid:key>/', EventEntriesPreview.as_view(), name='entries_preview'),
    path('<int:pk>/bills/<uuid:key>/', EventBills.as_view(), name='bills'),
    path('<int:pk>/bills/<uuid:key>/success/', EventBillsSuccess.as_view(), name='bills_success'),
]
