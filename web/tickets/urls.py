from django.urls import path
from . import views

app_name = "tickets"

urlpatterns = [
    # --- 一般ユーザー向け（案件・工程の進行） ---
    path("", views.ticket_list_view, name="list"),
    path("<int:ticket_id>/", views.ticket_detail_view, name="detail"),
    
    # 工程操作・MR承認
    path("phases/<int:phase_ticket_id>/submit/", views.phase_submit_approval_view, name="phase_submit_approval"),
    path("phases/<int:phase_ticket_id>/approve/", views.phase_approve_view, name="phase_approve"),
    path("phases/<int:phase_ticket_id>/reject/", views.phase_reject_view, name="phase_reject"),
    path("phases/<int:phase_ticket_id>/return/", views.phase_return_view, name="phase_return"),
    path("outputs/<int:output_id>/approve/", views.approve_fork_main_view, name="approve_fork_main"),

    # --- 管理者向け（マスタ設定） ---
    path("manage/", views.ticket_manage_view, name="manage"),
    path("manage/repos/create/", views.upstream_repo_create_view, name="upstream_repo_create"),
    path("manage/repos/<int:repo_id>/edit/", views.upstream_repo_edit_view, name="upstream_repo_edit"),
    path("manage/templates/create/", views.process_template_create_view, name="process_template_create"),
    path("manage/templates/<int:template_id>/edit/", views.process_template_edit_view, name="process_template_edit"),
    path("manage/create/", views.ticket_create_view, name="create"),

    # --- システム内部連携・Webhook ---
    path("webhooks/gitlab/", views.gitlab_webhook_view, name="gitlab_webhook"),
    path("internal/<int:ticket_id>/fork-completed/", views.internal_fork_completed_view, name="internal_fork_completed"),
]
