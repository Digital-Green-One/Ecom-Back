from django.urls import path

from apps.ai_manager.api import views

urlpatterns = [
    path("admin/ai/tool-calls", views.ToolCallLogView.as_view(), name="admin-ai-tool-calls"),
    path("ai/tools", views.ToolsView.as_view(), name="ai-tools"),
    path("ai/conversations", views.ConversationsView.as_view(), name="ai-conversations"),
    path(
        "ai/conversations/<uuid:conversation_id>",
        views.ConversationView.as_view(),
        name="ai-conversation",
    ),
    path(
        "ai/conversations/<uuid:conversation_id>/messages",
        views.MessagesView.as_view(),
        name="ai-messages",
    ),
]
