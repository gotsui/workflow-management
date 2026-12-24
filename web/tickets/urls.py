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
    path(
        "upstream-repos/",
        views.upstream_repo_list_view,
        name="upstream_repo_list",
    ),
    path(
        "upstream-repos/create/",
        views.upstream_repo_create_view,
        name="upstream_repo_create",
    ),
    path(
        "upstream-repos/<int:repo_id>/edit/",
        views.upstream_repo_edit_view,
        name="upstream_repo_edit",
    ),
    path(
        "templates/",
        views.process_template_list_view,
        name="process_template_list",
    ),
    path(
        "templates/create/",
        views.process_template_create_view,
        name="process_template_create",
    ),
    path(
        "templates/<int:template_id>/edit/",
        views.process_template_edit_view,
        name="process_template_edit",
    ),
    path(
        "phases/<int:phase_ticket_id>/submit/",
        views.phase_submit_approval_view,
        name="phase_submit_approval",
    ),
    path(
        "phases/<int:phase_ticket_id>/approve/",
        views.phase_approve_view,
        name="phase_approve",
    ),
    path(
        "phases/<int:phase_ticket_id>/reject/",
        views.phase_reject_view,
        name="phase_reject",
    ),
]
