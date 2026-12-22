from django.urls import path
from . import views

app_name = "tickets"

urlpatterns = [
    path("", views.ticket_list_view, name="list"),
    path("create/", views.ticket_create_view, name="create"),
    path("<int:ticket_id>/", views.ticket_detail_view, name="detail"),
    path(
        "<int:ticket_id>/assignees/",
        views.ticket_assignees_edit_view,
        name="assignees_edit",
    ),
    path(
        "<int:ticket_id>/reviewers/",
        views.ticket_reviewers_edit_view,
        name="reviewers_edit",
    ),
    path(
        "webhooks/gitlab/",
        views.gitlab_webhook_view,
        name="gitlab_webhook",
    ),
    path(
        "outputs/<int:output_id>/approve-fork-main/",
        views.approve_fork_main_view,
        name="approve_fork_main",
    ),
    path(
        "internal/<int:ticket_id>/fork-completed/",
        views.internal_fork_completed_view,
        name="internal_fork_completed",
    ),
]
