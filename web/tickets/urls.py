from django.urls import path
from . import views

app_name = "tickets"

urlpatterns = [
    path("", views.ticket_list_view, name="list"),
    path("create/", views.ticket_create_view, name="create"),
    path(
        "<int:ticket_id>/assignees/",
        views.ticket_assignees_edit_view,
        name="assignees_edit",
    ),
    path(
        "webhooks/gitlab/",
        views.gitlab_webhook_view,
        name="gitlab_webhook",
    ),
]
