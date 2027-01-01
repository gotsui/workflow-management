from django.urls import path
from . import views

app_name = "tickets"

urlpatterns = [
    # --- 一般ユーザー向け（案件・工程の進行） ---
    path("", views.project_list_view, name="list"),
    path("search/", views.project_search_view, name="search"),
    path("<int:project_id>/", views.project_detail_view, name="detail"),
    
    # 工程操作・MR承認
    path("phases/<int:phase_id>/submit/", views.phase_submit_approval_view, name="phase_submit_approval"),
    path("phases/<int:phase_id>/approve/", views.phase_approve_view, name="phase_approve"),
    path("phases/<int:phase_id>/reject/", views.phase_reject_view, name="phase_reject"),
    path("<int:project_id>/return/", views.phase_return_view, name="phase_return"),
    path("outputs/<int:output_id>/approve/", views.approve_fork_main_view, name="approve_fork_main"),

    # --- 管理者向け（マスタ設定） ---
    path("manage/", views.ticket_manage_view, name="manage"),
    path("manage/repos/create/", views.upstream_repository_create_view, name="upstream_repository_create"),
    path("manage/repos/<int:repo_id>/edit/", views.upstream_repository_edit_view, name="upstream_repository_edit"),
    path("manage/templates/create/", views.process_template_create_view, name="process_template_create"),
    path("manage/templates/<int:template_id>/edit/", views.process_template_edit_view, name="process_template_edit"),
    path("manage/create/", views.project_create_view, name="create"),

    # --- システム内部連携・Webhook ---
    path("webhooks/gitlab/", views.gitlab_webhook_view, name="gitlab_webhook"),
    path("internal/<int:project_id>/fork-completed/", views.internal_fork_completed_view, name="internal_fork_completed"),
]
