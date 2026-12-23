from django.conf import settings
from django.db import models
from django.utils import timezone

class Ticket(models.Model):
    STATUS_CHOICES = [
        ("in_progress", "対応中"),
        ("completed", "完了"),
    ]

    title = models.CharField("件名", max_length=200)
    description = models.TextField("内容", blank=True)
    due_date = models.DateField("期日", null=True, blank=True)
    source_project_url = models.URLField(
        "Fork元URL",
        blank=True,
        help_text="例: http://localhost:40080/gitlab/root/ticket-system",
    )
    source_project_id = models.PositiveIntegerField(
        "Fork元プロジェクトID",
        help_text="GitLabプロジェクト画面の Project ID（例: 1）",
    )
    forked_url = models.URLField("Fork先URL", blank=True)
    target_namespace = models.CharField(
        "Fork先ネームスペース",
        max_length=255,
        help_text="例: dev-team または e00101",
    )
    forked_project_id = models.PositiveIntegerField(
        "Fork先プロジェクトID",
        null=True,
        blank=True,
    )
    base_commit_sha = models.CharField("改修前SHA", max_length=40, blank=True)
    assignees = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="assigned_tickets",
        verbose_name="担当者",
    )
    reviewers = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="reviewing_tickets",
        verbose_name="確認者",
    )
    status = models.CharField(
        "チケット状態",
        max_length=20,
        choices=STATUS_CHOICES,
        default="in_progress",
    )
    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="reported_tickets",
        verbose_name="起票者",
    )
    created_at = models.DateTimeField("作成日時", auto_now_add=True)

    class Meta:
        ordering = ["-id"]

    @property
    def is_overdue(self) -> bool:
        if not self.due_date or self.status == "completed":
            return False
        return self.due_date < timezone.localdate()


class TicketOutput(models.Model):
    STAGE_CHOICES = [
        ("fork_main", "Fork先 develop → main"),
        ("upstream_develop", "Fork元 develop への反映 MR"),
    ]
    STATUS_CHOICES = [
        ("pending_approval", "承認待ち"),
        ("merged", "マージ済み"),
        ("building", "ビルド中"),
        ("build_passed", "ビルド成功・テスト待ち"),
        ("build_failed", "ビルド失敗"),
        ("test_passed", "テスト完了"),
    ]

    ticket = models.ForeignKey(
        "Ticket",
        on_delete=models.CASCADE,
        related_name="outputs",
    )
    stage = models.CharField("段階", max_length=24, choices=STAGE_CHOICES)
    target_project_id = models.PositiveIntegerField("MR作成先プロジェクトID")
    mr_iid = models.PositiveIntegerField("MR IID")
    mr_url = models.URLField("MR URL")
    status = models.CharField(
        "状態",
        max_length=24,
        choices=STATUS_CHOICES,
        default="pending_approval",
    )
    approved_at = models.DateTimeField("承認日時", null=True, blank=True)
    pipeline_id = models.PositiveIntegerField("パイプラインID", null=True, blank=True)
    pipeline_url = models.URLField("パイプラインURL", blank=True)
    artifact_url = models.URLField("ビルド成果物URL", blank=True)
    head_commit_sha = models.CharField("完了時点SHA", max_length=40, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_ticket_outputs",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["ticket", "stage", "mr_iid"],
                name="uniq_ticket_output_stage_mr",
            )
        ]