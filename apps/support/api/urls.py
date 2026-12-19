from django.urls import path

from apps.support.api import inquiries, views

urlpatterns = [
    path("support/tickets", views.TicketsView.as_view(), name="support-tickets"),
    path(
        "support/tickets/<uuid:ticket_id>", views.TicketDetailView.as_view(), name="support-ticket"
    ),
    path(
        "support/tickets/<uuid:ticket_id>/messages",
        views.MessagesView.as_view(),
        name="support-reply",
    ),
    path("support/tickets/<uuid:ticket_id>/close", views.CloseView.as_view(), name="support-close"),
    path("support/contact", inquiries.ContactView.as_view(), name="support-contact"),
    path("support/inquiries", inquiries.InquiryListView.as_view(), name="support-inquiries"),
    path(
        "support/inquiries/stats",
        inquiries.InquiryStatsView.as_view(),
        name="support-inquiry-stats",
    ),
    path(
        "support/inquiries/<uuid:inquiry_id>",
        inquiries.InquiryDetailView.as_view(),
        name="support-inquiry",
    ),
]
