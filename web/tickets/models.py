from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class UpstreamRepository(models.Model):
    name = models.CharField("リポジトリ表示名", max_length=100)
    is_active = models.BooleanField("有効", default=True)
    gitlab_url = models.URLField(
        "GitLab URL",
        help_text="例: http://localhost:40080/gitlab/root/ticket-system",
    )
    gitlab_project_id = models.PositiveIntegerField(
        "GitLab Project ID",
        unique=True,
        help_text="GitLabプロジェクト画面の Project ID（例: 1）",
    )
    default_target_namespace = models.CharField(
        "既定のFork先グループ",
        max_length=255,
        blank=True,
        help_text="例: fork-group（空欄の場合はチケット作成時に手入力）",
    )
    created_at = models.DateTimeField("作成日時", auto_now_add=True)
    updated_at = models.DateTimeField("更新日時", auto_now=True)

    class Meta:
        verbose_name = "本流リポジトリ"
        verbose_name_plural = "本流リポジトリ"
        ordering = ["name"]

    def __str__(self) -> str:
        return f"{self.name} (ID: {self.gitlab_project_id})"


class ProcessTemplate(models.Model):
    name = models.CharField("テンプレート名", max_length=100, unique=True)
    description = models.TextField("説明", blank=True)
    is_active = models.BooleanField("有効", default=True)
    created_at = models.DateTimeField("作成日時", auto_now_add=True)
    updated_at = models.DateTimeField("更新日時", auto_now=True)

    class Meta:
        verbose_name = "工程テンプレート"
        verbose_name_plural = "工程テンプレート"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class ProcessTemplatePhase(models.Model):
    PHASE_TYPE_CHOICES = [
        ("requirements", "要件定義"),
        ("basic_design", "基本設計"),
        ("detail_design", "詳細設計"),
        ("coding", "製造"),
        ("unit_test", "単体テスト"),
        ("integration_test", "結合テスト"),
        ("acceptance_test", "受入テスト"),
        ("release", "リリース"),
    ]

    template = models.ForeignKey(
        ProcessTemplate,
        on_delete=models.CASCADE,
        related_name="phases",
        verbose_name="工程テンプレート",
    )
    order = models.PositiveIntegerField("実施順序")
    phase_type = models.CharField(
        "工程",
        max_length=20,
        choices=PHASE_TYPE_CHOICES,
    )
    reject_to_phase = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="rejected_from_phases",
        verbose_name="差し戻し先工程",
        help_text="この工程でNGとなった場合に戻す工程（最初の工程は空欄）",
    )

    class Meta:
        verbose_name = "テンプレート工程"
        verbose_name_plural = "テンプレート工程"
        ordering = ["template", "order"]
        constraints = [
            models.UniqueConstraint(
                fields=["template", "order"],
                name="uniq_template_phase_order",
            ),
            models.UniqueConstraint(
                fields=["template", "phase_type"],
                name="uniq_template_phase_type",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.template.name} - {self.order}. {self.get_phase_type_display()}"


class ProcessTemplatePhaseOutput(models.Model):
    OUTPUT_TYPE_CHOICES = [
        ("document_requirements", "要件定義書"),
        ("document_basic_design", "基本設計書"),
        ("document_detail_design", "詳細設計書"),
        ("source_code", "ソースコード"),
        ("build_artifact", "ビルド成果物"),
        ("mr_develop_to_main", "MR（develop → main）"),
        ("test_report", "テスト結果報告書"),
        ("evidence", "エビデンス"),
        ("upstream_mr", "本流リポジトリMR"),
    ]

    template_phase = models.ForeignKey(
        ProcessTemplatePhase,
        on_delete=models.CASCADE,
        related_name="output_definitions",
        verbose_name="テンプレート工程",
    )
    output_type = models.CharField(
        "成果物種別",
        max_length=50,
        choices=OUTPUT_TYPE_CHOICES,
    )
    is_required = models.BooleanField("必須", default=True)
    validation_rule = models.JSONField("判定ルール", default=dict, blank=True)
    display_name = models.CharField("表示名", max_length=100)

    class Meta:
        verbose_name = "工程必須Output"
        verbose_name_plural = "工程必須Output"
        ordering = ["template_phase", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["template_phase", "output_type"],
                name="uniq_template_phase_output_type",
            )
        ]


class Ticket(models.Model):
    TICKET_TYPE_CHOICES = [
        ("project", "案件"),
        ("phase", "工程"),
        ("task", "作業"),
    ]
    STATUS_CHOICES = [
        ("not_started", "未着手"),
        ("in_progress", "対応中"),
        ("ready_for_application", "申請可能"),
        ("pending_approval", "確認待ち"),
        ("rejected", "差し戻し"),
        ("completed", "完了"),
        ("closed", "クローズ"),
    ]
    code = models.CharField("案件コード", max_length=100, unique=True, null=True, blank=True)
 
    ticket_type = models.CharField(
        "チケット種別",
        max_length=20,
        choices=TICKET_TYPE_CHOICES,
        default="project",
    )
    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="children",
        verbose_name="親チケット",
    )
    template = models.ForeignKey(
        ProcessTemplate,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tickets",
        verbose_name="適用工程テンプレート",
    )
    template_phase = models.ForeignKey(
        ProcessTemplatePhase,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tickets",
        verbose_name="対応テンプレート工程",
    )
    title = models.CharField("件名", max_length=200)
    description = models.TextField("内容", blank=True)
    due_date = models.DateField("期日", null=True, blank=True)
    status = models.CharField(
        "チケット状態",
        max_length=24,
        choices=STATUS_CHOICES,
        default="in_progress",
    )
    upstream_repo = models.ForeignKey(
        UpstreamRepository,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tickets",
        verbose_name="本流リポジトリ",
    )
    target_namespace = models.CharField(
        "Fork先ネームスペース",
        max_length=255,
        blank=True,
    )
    forked_url = models.URLField("Fork先URL", blank=True)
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
    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="reported_tickets",
        verbose_name="起票者",
    )
    created_at = models.DateTimeField("作成日時", auto_now_add=True)
    updated_at = models.DateTimeField("更新日時", auto_now=True)
    started_at = models.DateTimeField("開始日時", null=True, blank=True)
    completed_at = models.DateTimeField("完了日時", null=True, blank=True)

    class Meta:
        ordering = ["-id"]

    @property
    def is_overdue(self) -> bool:
        if not self.due_date or self.status == "completed":
            return False
        return self.due_date < timezone.localdate()

    @property
    def root_ticket(self) -> "Ticket":
        curr = self
        while curr.parent is not None:
            curr = curr.parent
        return curr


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


class StageArtifact(models.Model):
    OUTPUT_TYPE_CHOICES = ProcessTemplatePhaseOutput.OUTPUT_TYPE_CHOICES

    STATUS_CHOICES = [
        ("draft", "作業中"),
        ("ready", "申請可能"),
        ("invalid", "判定不可"),
    ]

    stage = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        related_name="stage_artifacts",
        verbose_name="工程",
    )
    output_type = models.CharField(
        "成果物種別",
        max_length=50,
        choices=OUTPUT_TYPE_CHOICES,
    )
    alfresco_node_id = models.CharField("AlfrescoノードID", max_length=200, blank=True)
    version_id = models.CharField("文書バージョンID", max_length=200, blank=True)
    content_hash = models.CharField("コンテンツハッシュ", max_length=128, blank=True)
    commit_sha = models.CharField("コミットSHA", max_length=40, blank=True)
    pipeline_id = models.PositiveIntegerField("パイプラインID", null=True, blank=True)
    pipeline_url = models.URLField("パイプラインURL", blank=True)
    artifact_uri = models.CharField("成果物URI", max_length=500, blank=True)
    artifact_hash = models.CharField("成果物ハッシュ", max_length=128, blank=True)
    mr_iid = models.PositiveIntegerField("MR IID", null=True, blank=True)
    mr_url = models.URLField("MR URL", blank=True)
    target_project_id = models.PositiveIntegerField("MR先プロジェクトID", null=True, blank=True)
    status = models.CharField("成果物状態", max_length=20, choices=STATUS_CHOICES, default="draft")
    metadata = models.JSONField("メタデータ", default=dict, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="updated_stage_artifacts",
    )
    created_at = models.DateTimeField("作成日時", auto_now_add=True)
    updated_at = models.DateTimeField("更新日時", auto_now=True)

    class Meta:
        ordering = ["stage", "output_type"]
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "output_type"],
                name="uniq_stage_artifact_output",
            )
        ]

    def is_complete(self, validation_rule: dict | None = None) -> bool:
        required_fields = {
            "document_requirements": ("alfresco_node_id", "version_id", "content_hash"),
            "document_basic_design": ("alfresco_node_id", "version_id", "content_hash"),
            "document_detail_design": ("alfresco_node_id", "version_id", "content_hash"),
            "test_report": ("alfresco_node_id", "version_id", "content_hash"),
            "source_code": ("commit_sha",),
            "build_artifact": ("commit_sha",),
            "mr_develop_to_main": ("mr_iid", "mr_url", "commit_sha"),
            "upstream_mr": ("mr_iid", "mr_url", "commit_sha"),
            "evidence": ("artifact_uri",),
        }
        required_any_fields = {
            "build_artifact": (("artifact_hash", "pipeline_id"),),
            "evidence": (("artifact_hash", "pipeline_id"),),
        }
        rule = validation_rule or {}
        fields = list(required_fields.get(self.output_type, ()))
        fields.extend(rule.get("required_fields", []))
        any_groups = list(required_any_fields.get(self.output_type, ()))
        any_groups.extend(rule.get("required_any", []))

        if any(not getattr(self, field, None) for field in fields):
            return False
        return all(
            any(getattr(self, field, None) for field in group)
            for group in any_groups
        )


class MergeRequestTracking(models.Model):
    PURPOSE_CHOICES = [
        ("develop_to_main", "開発リポジトリ develop → main"),
        ("upstream_develop", "本流 developへの反映"),
        ("other", "その他"),
    ]
    STATUS_CHOICES = [
        ("opened", "オープン"),
        ("approved", "承認済み"),
        ("merged", "マージ済み"),
        ("closed", "クローズ"),
        ("failed", "失敗"),
    ]

    project = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        related_name="project_merge_requests",
        verbose_name="案件",
    )
    stage = models.ForeignKey(
        Ticket,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="merge_requests",
        verbose_name="工程",
    )
    purpose = models.CharField("目的", max_length=30, choices=PURPOSE_CHOICES)
    source_project_id = models.PositiveIntegerField("ソースプロジェクトID", null=True, blank=True)
    target_project_id = models.PositiveIntegerField("MR先プロジェクトID")
    mr_iid = models.PositiveIntegerField("MR IID")
    mr_url = models.URLField("MR URL", blank=True)
    head_commit_sha = models.CharField("コミットSHA", max_length=40, blank=True)
    status = models.CharField("状態", max_length=20, choices=STATUS_CHOICES, default="opened")
    pipeline_id = models.PositiveIntegerField("パイプラインID", null=True, blank=True)
    pipeline_url = models.URLField("パイプラインURL", blank=True)
    artifact_uri = models.CharField("成果物URI", max_length=500, blank=True)
    created_by_system = models.BooleanField("システム作成", default=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_merge_requests",
    )
    approved_at = models.DateTimeField("承認日時", null=True, blank=True)
    merged_at = models.DateTimeField("マージ日時", null=True, blank=True)
    created_at = models.DateTimeField("作成日時", auto_now_add=True)
    updated_at = models.DateTimeField("更新日時", auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target_project_id", "mr_iid"],
                name="uniq_mr_tracking_project_iid",
            )
        ]


class ApprovalChain(models.Model):
    STATUS_CHOICES = [
        ("open", "申請中"),
        ("closed", "クローズ"),
    ]

    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        related_name="approval_chains",
        verbose_name="工程チケット",
        null=True,
        blank=True,
    )
    stage = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        related_name="stage_approval_chains",
        verbose_name="工程",
        null=True,
        blank=True,
    )
    status = models.CharField(
        "申請チェーン状態",
        max_length=20,
        choices=STATUS_CHOICES,
        default="open",
    )
    cycle = models.PositiveIntegerField("申請サイクル", default=1)
    opened_at = models.DateTimeField("開始日時", auto_now_add=True)
    closed_at = models.DateTimeField("クローズ日時", null=True, blank=True)
    closed_reason = models.CharField(
        "クローズ理由",
        max_length=30,
        blank=True,
    )

    class Meta:
        ordering = ["-opened_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["ticket", "cycle"],
                name="uniq_approval_chain_ticket_cycle",
            ),
            models.UniqueConstraint(
                fields=["stage", "cycle"],
                name="uniq_stage_approval_chain_cycle",
            ),
        ]


class ApprovalApplication(models.Model):
    STATUS_CHOICES = [
        ("submitted", "申請中"),
        ("approved", "承認済み"),
        ("rejected", "却下"),
    ]

    chain = models.ForeignKey(
        ApprovalChain,
        on_delete=models.CASCADE,
        related_name="applications",
        verbose_name="申請チェーン",
    )
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="submitted_approval_applications",
        verbose_name="申請者",
    )
    status = models.CharField(
        "申請状態",
        max_length=20,
        choices=STATUS_CHOICES,
        default="submitted",
    )
    comment = models.TextField("申請コメント", blank=True)
    submitted_at = models.DateTimeField("申請日時", auto_now_add=True)
    application_no = models.PositiveIntegerField("チェーン内申請番号", default=1)
    target_commit_sha = models.CharField("検証対象コミットSHA", max_length=40, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="reviewed_approval_applications",
        verbose_name="確認者",
    )
    reviewed_at = models.DateTimeField("確認日時", null=True, blank=True)
    review_comment = models.TextField("却下・承認コメント", blank=True)

    class Meta:
        ordering = ["-submitted_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["chain", "application_no"],
                name="uniq_chain_application_no",
            )
        ]


class ApplicationSnapshot(models.Model):
    KIND_CHOICES = [
        ("document", "文書"),
        ("code", "ソースコード"),
        ("build", "ビルド成果物"),
        ("evidence", "エビデンス"),
    ]

    application = models.ForeignKey(
        ApprovalApplication,
        on_delete=models.CASCADE,
        related_name="snapshots",
        verbose_name="承認申請",
    )
    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        related_name="application_snapshots",
        verbose_name="工程チケット",
        null=True,
        blank=True,
    )
    output_type = models.CharField(
        "Output種別",
        max_length=50,
        choices=ProcessTemplatePhaseOutput.OUTPUT_TYPE_CHOICES,
        blank=True,
    )
    kind = models.CharField("成果物種別", max_length=20, choices=KIND_CHOICES)
    reference = models.CharField("成果物参照", max_length=500, blank=True)
    version_id = models.CharField("文書バージョンID", max_length=200, blank=True)
    content_hash = models.CharField("コンテンツハッシュ", max_length=128, blank=True)
    commit_sha = models.CharField("コミットSHA", max_length=40, blank=True)
    artifact_id = models.CharField("成果物ID", max_length=200, blank=True)
    artifact_uri = models.CharField("成果物URI", max_length=500, blank=True)
    artifact_hash = models.CharField("成果物ハッシュ", max_length=128, blank=True)
    mr_iid = models.PositiveIntegerField("MR IID", null=True, blank=True)
    mr_url = models.URLField("MR URL", blank=True)
    pipeline_id = models.PositiveIntegerField("CIジョブID", null=True, blank=True)
    parsed_metadata = models.JSONField("解析済みメタデータ", default=dict, blank=True)
    created_at = models.DateTimeField("記録日時", auto_now_add=True)

    class Meta:
        ordering = ["kind", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["application", "output_type"],
                name="uniq_application_snapshot_output",
                condition=~models.Q(output_type=""),
            )
        ]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Application snapshots are immutable")
        super().save(*args, **kwargs)


class AuditEvent(models.Model):
    ACTION_CHOICES = [
        ("submitted", "承認申請"),
        ("approved", "承認"),
        ("rejected", "却下"),
        ("returned", "工程差し戻し"),
        ("phase_completed", "工程完了"),
        ("phase_started", "工程開始"),
        ("chain_closed", "申請チェーンクローズ"),
    ]

    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        related_name="audit_events",
        verbose_name="チケット",
    )
    application = models.ForeignKey(
        ApprovalApplication,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_events",
        verbose_name="承認申請",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="ticket_audit_events",
        verbose_name="操作者",
        null=True,
        blank=True,
    )
    project = models.ForeignKey(
        Ticket,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="project_audit_events",
        verbose_name="案件",
    )
    stage = models.ForeignKey(
        Ticket,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stage_audit_events",
        verbose_name="工程",
    )
    actor_type = models.CharField("操作者種別", max_length=20, default="user")
    entity_type = models.CharField("エンティティ種別", max_length=30, blank=True)
    entity_id = models.CharField("エンティティID", max_length=100, blank=True)
    request_id = models.CharField("相関ID", max_length=100, blank=True)
    action = models.CharField("操作", max_length=30, choices=ACTION_CHOICES)
    comment = models.TextField("コメント", blank=True)
    detail = models.JSONField("詳細", default=dict, blank=True)
    created_at = models.DateTimeField("操作日時", auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["project", "created_at"], name="audit_project_time_idx"),
            models.Index(fields=["stage", "created_at"], name="audit_stage_time_idx"),
            models.Index(fields=["entity_type", "entity_id", "created_at"], name="audit_entity_time_idx"),
            models.Index(fields=["action", "created_at"], name="audit_action_time_idx"),

        ]


class EntityFieldHistory(models.Model):
    entity_type = models.CharField("エンティティ種別", max_length=30)
    entity_id = models.CharField("エンティティID", max_length=100)
    field_name = models.CharField("項目名", max_length=100)
    old_value = models.JSONField("変更前", null=True, blank=True)
    new_value = models.JSONField("変更後", null=True, blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="entity_field_changes",
    )
    audit_event = models.ForeignKey(
        AuditEvent,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="field_histories",
    )
    created_at = models.DateTimeField("変更日時", auto_now_add=True)


class UserExternalAccount(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="external_account",
    )
    gitlab_user_id = models.PositiveIntegerField("GitLab User ID", null=True, blank=True)
    gitlab_username = models.CharField("GitLabユーザー名", max_length=255, blank=True)
    devserver_username = models.CharField("開発サーバーユーザー名", max_length=255, blank=True)
    ssh_public_key = models.TextField("SSH公開鍵", blank=True)
    created_at = models.DateTimeField("作成日時", auto_now_add=True)
    updated_at = models.DateTimeField("更新日時", auto_now=True)


class ProjectWorkspace(models.Model):
    STATUS_CHOICES = [
        ("pending", "準備中"),
        ("ready", "利用可能"),
        ("failed", "失敗"),
        ("cleaned", "クリーンアップ済み"),
    ]

    project = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        related_name="workspaces",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="project_workspaces",
    )
    host = models.CharField("ホスト", max_length=255, blank=True)
    path = models.CharField("作業場所", max_length=500, blank=True)
    provision_status = models.CharField(
        "準備状態",
        max_length=20,
        choices=STATUS_CHOICES,
        default="pending",
    )
    last_daily_snapshot_at = models.DateTimeField("最終日次スナップショット", null=True, blank=True)
    cleaned_up_at = models.DateTimeField("クリーンアップ日時", null=True, blank=True)
    metadata = models.JSONField("メタデータ", default=dict, blank=True)
    created_at = models.DateTimeField("作成日時", auto_now_add=True)
    updated_at = models.DateTimeField("更新日時", auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["project", "user"],
                name="uniq_project_workspace_user",
            )
        ]


class IdempotencyRecord(models.Model):
    STATUS_CHOICES = [
        ("processing", "処理中"),
        ("succeeded", "成功"),
        ("failed", "失敗"),
    ]

    scope = models.CharField("スコープ", max_length=100)
    key = models.CharField("業務キー", max_length=255)
    status = models.CharField("状態", max_length=20, choices=STATUS_CHOICES)
    result = models.JSONField("結果", default=dict, blank=True)
    created_at = models.DateTimeField("作成日時", auto_now_add=True)
    expires_at = models.DateTimeField("有効期限", null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["scope", "key"],
                name="uniq_idempotency_scope_key",
            )
        ]


class IntegrationOutbox(models.Model):
    STATUS_CHOICES = [
        ("pending", "待機中"),
        ("running", "実行中"),
        ("succeeded", "成功"),
        ("failed", "失敗"),
    ]

    job_type = models.CharField("ジョブ種別", max_length=100)
    project = models.ForeignKey(Ticket, on_delete=models.CASCADE, null=True, blank=True)
    stage = models.ForeignKey(Ticket, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    application = models.ForeignKey(
        ApprovalApplication,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )
    payload = models.JSONField("ペイロード", default=dict)
    status = models.CharField("状態", max_length=20, choices=STATUS_CHOICES, default="pending")
    attempt_count = models.PositiveIntegerField("試行回数", default=0)
    last_error = models.TextField("最終エラー", blank=True)
    created_at = models.DateTimeField("作成日時", auto_now_add=True)
    updated_at = models.DateTimeField("更新日時", auto_now=True)