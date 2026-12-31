from django.conf import settings
from django.contrib.auth import get_user_model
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
        verbose_name = "V字モデルテンプレート"
        verbose_name_plural = "V字モデルテンプレート"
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
    reject_to_phases = models.ManyToManyField(
        "self",
        symmetrical=False,
        blank=True,
        related_name="rejected_from_phases",
        verbose_name="差し戻し先候補",
        help_text="現在の工程より前の工程から、差し戻し先として許可する候補を選択してください。",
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
        ("test_specification", "テスト仕様書"),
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


class ProcessTemplatePhaseInput(models.Model):
    OUTPUT_TYPE_CHOICES = ProcessTemplatePhaseOutput.OUTPUT_TYPE_CHOICES

    template_phase = models.ForeignKey(
        ProcessTemplatePhase,
        on_delete=models.CASCADE,
        related_name="input_definitions",
        verbose_name="テンプレート工程",
    )
    input_type = models.CharField(
        "成果物種別",
        max_length=50,
        choices=OUTPUT_TYPE_CHOICES,
    )
    is_required = models.BooleanField("必須", default=False)
    auto_inherit = models.BooleanField("前工程から自動引継ぎ", default=False)
    display_name = models.CharField("表示名", max_length=100)

    class Meta:
        verbose_name = "工程Input"
        verbose_name_plural = "工程Input"
        ordering = ["template_phase", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["template_phase", "input_type"],
                name="uniq_template_phase_input_type",
            )
        ]


class Project(models.Model):
    code = models.CharField(max_length=100, unique=True, null=True, blank=True)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=24)
    template = models.ForeignKey(
        ProcessTemplate,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    upstream_repository = models.ForeignKey(
        UpstreamRepository,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    target_namespace = models.CharField(max_length=255, blank=True)
    forked_url = models.URLField(blank=True)
    forked_project_id = models.PositiveIntegerField(null=True, blank=True)
    base_commit_sha = models.CharField(max_length=40, blank=True)
    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="erd_reported_projects",
    )
    due_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "project"
        verbose_name = "案件"
        verbose_name_plural = "案件"
        ordering = ["-id"]

    @property
    def is_overdue(self) -> bool:
        if not self.due_date or self.status == "completed":
            return False
        return self.due_date < timezone.localdate()

    @property
    def assignees(self):
        return get_user_model().objects.filter(
            project_memberships__project=self,
            project_memberships__role="assignee",
        ).distinct()

    @property
    def reviewers(self):
        return get_user_model().objects.filter(
            project_memberships__project=self,
            project_memberships__role="reviewer",
        ).distinct()

    def get_status_display(self) -> str:
        choices = dict([
            ("not_started", "未着手"),
            ("in_progress", "対応中"),
            ("ready_for_application", "確認待ち"),
            ("rejected", "差し戻し"),
            ("completed", "完了"),
            ("closed", "クローズ"),
        ])
        return choices.get(self.status, self.status)


class ProjectMember(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="members")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="project_memberships",
    )
    role = models.CharField(max_length=30)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "project_member"
        verbose_name = "案件メンバー"
        verbose_name_plural = "案件メンバー"
        constraints = [
            models.UniqueConstraint(
                fields=["project", "user", "role"],
                name="uniq_project_member_user_role",
            )
        ]


class ProjectPhase(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="phases")
    template_phase = models.ForeignKey(
        ProcessTemplatePhase,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )
    phase_type = models.CharField(max_length=20, blank=True)
    sequence_no = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=24)
    due_date = models.DateField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "project_phase"
        verbose_name = "案件工程"
        verbose_name_plural = "案件工程"
        ordering = ["sequence_no", "id"]

    @property
    def title(self) -> str:
        name = (
            self.template_phase.get_phase_type_display()
            if self.template_phase
            else self.phase_type
        )
        return f"[{name}] {self.project.title}"

    @property
    def assignees(self):
        return get_user_model().objects.filter(
            phase_memberships__phase=self,
            phase_memberships__role="assignee",
        ).distinct()

    @property
    def reviewers(self):
        return get_user_model().objects.filter(
            phase_memberships__phase=self,
            phase_memberships__role="reviewer",
        ).distinct()

    @property
    def is_overdue(self) -> bool:
        if not self.due_date or self.status == "completed":
            return False
        return self.due_date < timezone.localdate()

    def get_status_display(self) -> str:
        choices = dict([
            ("not_started", "未着手"),
            ("in_progress", "対応中"),
            ("ready_for_application", "申請可能"),
            ("pending_approval", "確認待ち"),
            ("rejected", "差し戻し"),
            ("completed", "完了"),
            ("closed", "クローズ"),
        ])
        return choices.get(self.status, self.status)


class PhaseMember(models.Model):
    phase = models.ForeignKey(ProjectPhase, on_delete=models.CASCADE, related_name="members")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="phase_memberships",
    )
    role = models.CharField(max_length=30)

    class Meta:
        db_table = "phase_member"
        verbose_name = "工程メンバー"
        verbose_name_plural = "工程メンバー"
        constraints = [
            models.UniqueConstraint(
                fields=["phase", "user", "role"],
                name="uniq_phase_member_user_role",
            )
        ]


class StageArtifact(models.Model):
    OUTPUT_TYPE_CHOICES = ProcessTemplatePhaseOutput.OUTPUT_TYPE_CHOICES
    ARTIFACT_ROLE_CHOICES = [
        ("input", "Input"),
        ("output", "Output"),
    ]

    STATUS_CHOICES = [
        ("draft", "作業中"),
        ("ready", "申請可能"),
        ("invalid", "判定不可"),
    ]

    stage = models.ForeignKey(
        ProjectPhase,
        on_delete=models.CASCADE,
        related_name="stage_artifacts",
        verbose_name="工程",
    )
    output_type = models.CharField(
        "成果物種別",
        max_length=50,
        choices=OUTPUT_TYPE_CHOICES,
    )
    artifact_role = models.CharField(
        "成果物区分",
        max_length=10,
        choices=ARTIFACT_ROLE_CHOICES,
        default="output",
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
        verbose_name = "工程成果物参照"
        verbose_name_plural = "工程成果物参照"
        ordering = ["stage", "output_type"]
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "artifact_role", "output_type"],
                name="uniq_stage_artifact_role_output",
            )
        ]

    def is_complete(self, validation_rule: dict | None = None) -> bool:
        required_fields = {
            "document_requirements": ("alfresco_node_id", "version_id", "content_hash"),
            "document_basic_design": ("alfresco_node_id", "version_id", "content_hash"),
            "document_detail_design": ("alfresco_node_id", "version_id", "content_hash"),
            "test_report": ("alfresco_node_id", "version_id", "content_hash"),
            "test_specification": ("alfresco_node_id", "version_id", "content_hash"),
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
        Project,
        on_delete=models.CASCADE,
        related_name="project_merge_requests",
        verbose_name="案件",
    )
    stage = models.ForeignKey(
        ProjectPhase,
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
        verbose_name = "MR追跡"
        verbose_name_plural = "MR追跡"
        constraints = [
            models.UniqueConstraint(
                fields=["target_project_id", "mr_iid"],
                name="uniq_mr_tracking_project_iid",
            )
        ]


class ApprovalChain(models.Model):
    CHAIN_STATUS_CHOICES = [
        ("open", "申請中"),
        ("closed", "クローズ"),
    ]

    phase = models.ForeignKey(
        ProjectPhase,
        on_delete=models.CASCADE,
        related_name="approval_chains",
    )
    cycle = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=20, choices=CHAIN_STATUS_CHOICES, default="open")
    closed_reason = models.CharField(max_length=30, blank=True)
    opened_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "approval_chain"
        verbose_name = "申請チェーン"
        verbose_name_plural = "申請チェーン"
        constraints = [
            models.UniqueConstraint(
                fields=["phase", "cycle"],
                name="uniq_project_phase_chain_cycle",
            )
        ]


class ApprovalApplication(models.Model):
    STATUS_CHOICES = [
        ("submitted", "申請中"),
        ("approved", "承認済み"),
        ("rejected", "却下"),
    ]
    CHAIN_STATUS_CHOICES = [
        ("open", "申請中"),
        ("closed", "クローズ"),
    ]

    chain = models.ForeignKey(
        ApprovalChain,
        on_delete=models.CASCADE,
        related_name="applications",
        null=True,
        blank=True,
    )
    stage = models.ForeignKey(
        ProjectPhase,
        on_delete=models.CASCADE,
        related_name="approval_applications",
        verbose_name="工程チケット",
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
    chain_cycle = models.PositiveIntegerField("申請チェーンサイクル", default=1)
    chain_status = models.CharField(
        "申請チェーン状態",
        max_length=20,
        choices=CHAIN_STATUS_CHOICES,
        default="open",
    )
    chain_closed_at = models.DateTimeField("チェーンクローズ日時", null=True, blank=True)
    chain_closed_reason = models.CharField("チェーンクローズ理由", max_length=30, blank=True)
    target_commit_sha = models.CharField("検証対象コミットSHA", max_length=40, blank=True)
    snapshots = models.JSONField("申請時スナップショット", default=list, blank=True)

    class Meta:
        verbose_name = "承認申請"
        verbose_name_plural = "承認申請"
        ordering = ["-submitted_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "chain_cycle", "application_no"],
                name="uniq_stage_cycle_application_no",
            )
        ]

    def save(self, *args, **kwargs):
        if self.pk:
            original_snapshots = type(self).objects.filter(pk=self.pk).values_list(
                "snapshots", flat=True
            ).first()
            if original_snapshots != self.snapshots:
                raise ValidationError("Approval application snapshots are immutable")
        super().save(*args, **kwargs)


class ApplicationSnapshotItem(models.Model):
    application = models.ForeignKey(
        ApprovalApplication,
        on_delete=models.CASCADE,
        related_name="snapshot_items",
    )
    output_type = models.CharField(max_length=50, blank=True)
    kind = models.CharField(max_length=20)
    version_id = models.CharField(max_length=200, blank=True)
    content_hash = models.CharField(max_length=128, blank=True)
    commit_sha = models.CharField(max_length=40, blank=True)
    artifact_uri = models.CharField(max_length=500, blank=True)
    artifact_hash = models.CharField(max_length=128, blank=True)
    pipeline_id = models.PositiveIntegerField(null=True, blank=True)
    mr_iid = models.PositiveIntegerField(null=True, blank=True)
    mr_url = models.URLField(blank=True)
    reference = models.CharField(max_length=500, blank=True)
    parsed_metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "application_snapshot_item"
        verbose_name = "申請スナップショット明細"
        verbose_name_plural = "申請スナップショット明細"


class ApprovalHistory(models.Model):
    DECISION_CHOICES = [
        ("approved", "承認"),
        ("rejected", "却下"),
    ]

    application = models.ForeignKey(
        ApprovalApplication,
        on_delete=models.CASCADE,
        related_name="approval_history",
        verbose_name="承認申請",
    )
    decision = models.CharField("判断", max_length=20, choices=DECISION_CHOICES)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="approval_history",
        verbose_name="確認者",
        null=True,
        blank=True,
    )
    comment = models.TextField("判断コメント", blank=True)
    decided_at = models.DateTimeField("判断日時", auto_now_add=True)

    class Meta:
        verbose_name = "承認履歴"
        verbose_name_plural = "承認履歴"
        ordering = ["decided_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["application"],
                name="uniq_approval_history_application",
            )
        ]

class UpdateHistory(models.Model):
    ACTION_CHOICES = [
        ("submitted", "承認申請"),
        ("approved", "承認"),
        ("rejected", "却下"),
        ("returned", "工程差し戻し"),
        ("phase_completed", "工程完了"),
        ("phase_started", "工程開始"),
        ("chain_closed", "申請チェーンクローズ"),
    ]

    application = models.ForeignKey(
        ApprovalApplication,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="update_histories",
        verbose_name="承認申請",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="acted_update_histories",
        verbose_name="操作者",
        null=True,
        blank=True,
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="project_update_histories",
        verbose_name="案件",
    )
    stage = models.ForeignKey(
        ProjectPhase,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stage_update_histories",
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
        db_table = "update_history"
        verbose_name = "更新履歴"
        verbose_name_plural = "更新履歴"
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["project", "created_at"], name="audit_project_time_idx"),
            models.Index(fields=["stage", "created_at"], name="audit_stage_time_idx"),
            models.Index(fields=["entity_type", "entity_id", "created_at"], name="audit_entity_time_idx"),
            models.Index(fields=["action", "created_at"], name="audit_action_time_idx"),

        ]


class HistoryDetail(models.Model):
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
    update_history = models.ForeignKey(
        UpdateHistory,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="field_histories",
    )
    created_at = models.DateTimeField("変更日時", auto_now_add=True)

    class Meta:
        db_table = "update_history_detail"
        verbose_name = "更新履歴詳細"
        verbose_name_plural = "更新履歴詳細"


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

    class Meta:
        verbose_name = "外部アカウント連携"
        verbose_name_plural = "外部アカウント連携"


class ProjectWorkspace(models.Model):
    STATUS_CHOICES = [
        ("pending", "準備中"),
        ("ready", "利用可能"),
        ("failed", "失敗"),
        ("cleaned", "クリーンアップ済み"),
    ]

    project = models.ForeignKey(
        Project,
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
        verbose_name = "案件作業領域"
        verbose_name_plural = "案件作業領域"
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
        verbose_name = "冪等管理"
        verbose_name_plural = "冪等管理"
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
    project = models.ForeignKey(Project, on_delete=models.CASCADE, null=True, blank=True)
    stage = models.ForeignKey(ProjectPhase, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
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

    class Meta:
        verbose_name = "外部連携ジョブ"
        verbose_name_plural = "外部連携ジョブ"