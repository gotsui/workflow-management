from django.conf import settings
from django.db import models

class Ticket(models.Model):
    title = models.CharField("件名", max_length=200)
    description = models.TextField("内容", blank=True)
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
    assignees = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="assigned_tickets",
        verbose_name="担当者",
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
