from django.urls import path

from apps.support.api import views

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
]
